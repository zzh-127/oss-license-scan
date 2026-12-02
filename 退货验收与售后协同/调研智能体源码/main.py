"""万象优选 · 退货验收与售后协同 —— 调研智能体（Wiki + RAG + Harness + 分层权限）

参照「种植灌溉与农事记录 · 调研智能体」的形态实现，内容为本站项目的 35 条访谈事实。
数据均为训练场景合成事实。
"""
import base64, hashlib, hmac, json, os, re, sqlite3, time
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

BASE = Path(__file__).resolve().parent
DB = BASE / "data" / "app.db"
DB.parent.mkdir(parents=True, exist_ok=True)

# 管理员种子口令（问答已匿名开放，登录仅用于管理后台）；口令以本常量为准，启动时对齐旧库
ADMIN_SEED_PASSWORD = "Ka4kXTi9Ue"

RAW = json.load(open(BASE / "data" / "facts.json", encoding="utf-8"))
FACTS = [{
    "evidence_id": f["id"].replace("ecommerce-returns-", ""),
    "role": f["role"], "character": f["character"], "topic": f["topic"],
    "text": f["text"], "source": f["evidence"],
} for f in RAW["facts"]]

# ---------------- 知识图谱内容 ----------------
ROLES = [
    {"post": "售后运营经理", "name": "顾明岚", "focus": "业务目标、试点决策与验收",
     "authority": "首期预算 15 万元上限，超支需额外审批", "veto": "推动立项，能否决范围变更"},
    {"post": "退货质检员", "name": "林亦舟", "focus": "现场操作与异常处理",
     "authority": "无自动退款权、无改判定权", "veto": "否"},
    {"post": "售后工单员", "name": "唐映秋", "focus": "流程交接与资料责任",
     "authority": "不能代风险专员签核、不能批准范围外操作", "veto": "否"},
    {"post": "OMS 工程师", "name": "秦芮", "focus": "系统数据与集成条件",
     "authority": "系统只读，不自动退款或认定欺诈", "veto": "否"},
    {"post": "交易风险专员", "name": "傅景", "focus": "风险控制与审核边界",
     "authority": "退款审批与欺诈认定须本人签核", "veto": "可否决上线"},
    {"post": "消费者服务主管", "name": "叶书", "focus": "客户体验与协作反馈",
     "authority": "无指标定义权（待核实）", "veto": "否"},
]

OPPS = [
    {"opportunity_id": "O1", "name": "签收→排检状态空窗可视化",
     "trigger": "物流显示仓库签收但质检未排到，客服只能答「还没轮到」（f10）",
     "result": "等待可解释：显示卡点节点、责任岗位与数据更新时间；不再以「未轮到」作答",
     "refs": ["f10", "f12", "f30", "f34"]},
    {"opportunity_id": "O2", "name": "异常件分派与认领",
     "trigger": "一包多单、退回件数与申请不符，只能暂停等人工核对、无人认领（f11）",
     "result": "异常提示落到具体包裹与核对清单，工单员认领后才算接手；不自动关闭（f23、f25）",
     "refs": ["f11", "f15", "f25", "f44"]},
    {"opportunity_id": "O3", "name": "三套完成口径治理",
     "trigger": "客服按到仓、仓库按验收、财务按到账，同一单三种「完成」（f50）",
     "result": "分岗记录完成时间、固定分母与统计周期；口径不统一则收益不可度量（前置条件）",
     "refs": ["f50", "f53", "f33"]},
    {"opportunity_id": "O4", "name": "交接确认留痕",
     "trigger": "责任转移以「我发出去了」为准，接手人未确认也算完成（f23）",
     "result": "交接五要素齐备且接手人确认接手，待办才关闭；超时升级运营经理（f25）",
     "refs": ["f23", "f25", "f45"]},
    {"opportunity_id": "O5", "name": "现场说明随单流转",
     "trigger": "关键说明留在个人便签或群里，事后补录、不随单交接（f14）",
     "result": "当班补录且说明随单交接，补录前视为资料不完整；客服不再重复确认",
     "refs": ["f14", "f21", "f43"]},
]

METRICS = [
    {"metric_id": "M1", "name": "端到端退货周期", "current": "约 6 天（目标 3 天）",
     "owner": "顾明岚", "status": "估计值：起止点未定义（审批通过 vs 到账，f01、f53）"},
    {"metric_id": "M2", "name": "状态类催问占比", "current": "约 42%（目标 20%）",
     "owner": "叶书", "status": "估计值：分子可信、分母未定义（f00）"},
    {"metric_id": "M3", "name": "单次状态解释耗时", "current": "约 4 分钟",
     "owner": "林亦舟", "status": "事实确认（f12）"},
    {"metric_id": "M4", "name": "日均退货包裹量", "current": "1500 件",
     "owner": "秦芮", "status": "事实确认（f12、f51）"},
    {"metric_id": "M5", "name": "签收→排检等待时长", "current": "无统计",
     "owner": "唐映秋 + 林亦舟", "status": "待采集：系统无排程数据（f10、f30）"},
    {"metric_id": "M6", "name": "异常件占比与停留", "current": "无统计",
     "owner": "林亦舟", "status": "待采集：无统计字段（f11）"},
    {"metric_id": "M7", "name": "三口径完成差异", "current": "1 098 件（10.5%）",
     "owner": "叶书", "status": "实测对照：10 500 / 9 847 / 9 402（f53）"},
    {"metric_id": "M8", "name": "状态解释准确率", "current": "无基线（要求 99%）",
     "owner": "顾明岚", "status": "待采集：无基线可比（f02）"},
    {"metric_id": "M9", "name": "未验收自动退款", "current": "0（红线要求）",
     "owner": "傅景", "status": "验收门槛，触发即熔断（f02、f41、f42）"},
]

# ---------------- 鉴权与审计（SQLite） ----------------
def db():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS users(
            username TEXT PRIMARY KEY, password TEXT, display_name TEXT, role TEXT)""")
        c.execute("""CREATE TABLE IF NOT EXISTS audit(
            id INTEGER PRIMARY KEY AUTOINCREMENT, time INTEGER, username TEXT,
            action TEXT, detail TEXT)""")
        c.execute("""CREATE TABLE IF NOT EXISTS sessions(
            token TEXT PRIMARY KEY, username TEXT, created INTEGER)""")
        row = c.execute("SELECT count(*) n FROM users WHERE role='admin'").fetchone()
        if row["n"] == 0:
            c.execute("INSERT OR IGNORE INTO users VALUES(?,?,?,?)",
                      ("admin", sha(ADMIN_SEED_PASSWORD), "系统管理员", "admin"))
        # 口令以代码种子为准：旧库残留的 admin 口令在启动时对齐（防止部署间数据库保留导致改口令不生效）
        c.execute("UPDATE users SET password=? WHERE username='admin' AND password<>?",
                  (sha(ADMIN_SEED_PASSWORD), sha(ADMIN_SEED_PASSWORD)))
        # 兼容旧库：明文密码迁移为哈希
        for r in c.execute("SELECT username,password FROM users").fetchall():
            if len(r["password"]) != 64:
                c.execute("UPDATE users SET password=? WHERE username=?", (sha(r["password"]), r["username"]))

def sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()

init_db()

def audit(username, action, detail):
    with db() as c:
        c.execute("INSERT INTO audit(time,username,action,detail) VALUES(?,?,?,?)",
                  (int(time.time()), username, action, detail))

def ok(data):
    return {"ok": True, "data": data}

def err(msg, code=400):
    return JSONResponse({"ok": False, "error": {"msg": msg}}, status_code=code)

SECRET = os.environ.get("APP_SECRET", "returns-agent-mvp-demo-secret").encode()

def make_token(user: dict) -> str:
    payload = {"u": user["username"], "d": user["display_name"], "r": user["role"],
               "exp": int(time.time()) + 7 * 86400}
    raw = base64.urlsafe_b64encode(json.dumps(payload, ensure_ascii=False).encode()).decode().rstrip("=")
    sig = hmac.new(SECRET, raw.encode(), hashlib.sha256).hexdigest()[:32]
    return raw + "." + sig

def parse_token(tok: str):
    try:
        raw, sig = tok.rsplit(".", 1)
        if hmac.new(SECRET, raw.encode(), hashlib.sha256).hexdigest()[:32] != sig:
            return None
        body = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
        if body.get("exp", 0) < time.time():
            return None
        return {"username": body["u"], "display_name": body["d"], "role": body["r"]}
    except Exception:
        return None

def current_user(request: Request = None, authorization: str | None = None):
    """令牌可放在 ?token= 查询参数或 Authorization 头（分享网关会剥离自定义头）。"""
    tok = ""
    if request is not None:
        tok = request.query_params.get("token") or request.headers.get("x-auth-token") or ""
    if not tok and authorization and authorization.startswith("Bearer "):
        tok = authorization[7:]
    return parse_token(tok) if tok else None

# ---------------- RAG ----------------
SYNONYMS = {
    "一包多单": ["多个订单", "件数", "不一致"], "卡在哪": ["签收", "排检", "等待"],
    "黑箱": ["签收", "排检", "状态"], "多久": ["天", "时长", "周期"],
    "红线": ["不能", "权限", "退款"], "异常件": ["异常", "不一致", "分派"],
    "完成": ["到仓", "验收", "到账"], "口径": ["到仓", "验收", "到账"],
    "交接": ["接手", "确认", "待办"], "便签": ["个人便签", "群里", "补录"],
    "权限": ["授权", "岗位", "签核"], "审计": ["留痕", "版本", "签核人"],
    "慢": ["等待", "排检", "时长", "延误"], "卡": ["等待", "排检", "停滞"],
    "催": ["催问", "状态", "客服"], "退款": ["到账", "签核", "判定"],
    "验收": ["到仓", "质检", "判定"], "负责": ["岗位", "签核", "责任"],
}

# 疑问词与口头语先剥离：否则「退货验收为什么慢」会被当成一个完整检索词
STOP_PHRASES = ["请问", "我想知道", "想知道", "帮我", "为什么", "为啥", "怎么样", "怎么",
                "如何", "多长时间", "多少", "是什么", "什么", "能否", "能不能", "可不可以",
                "是否", "可以", "一下", "的话", "多久", "吗", "呢", "吧", "呀", "啊", "嘛", "的", "了"]
SPLIT_RE = re.compile(r"[\s，。？?！!、；;：:,\.\(\)（）\[\]【】\"'“”‘’]+")

def bigrams(s: str):
    return {s[i:i + 2] for i in range(len(s) - 1)} if len(s) > 1 else {s}

def query_units(q: str):
    s = q or ""
    for p in STOP_PHRASES:
        s = s.replace(p, " ")
    parts = [p.strip() for p in SPLIT_RE.split(s) if p.strip()]
    return parts or ([q.strip()] if q.strip() else [])

def retrieve(q: str, top: int = 3):
    units = query_units(q)
    if not units:
        return []
    expanded = list(units)
    joined = "".join(units)
    for k, vs in SYNONYMS.items():
        if k in q or k in joined:
            expanded.extend(vs)
    expanded = list(dict.fromkeys([e for e in expanded if e]))
    syn_only = [e for e in expanded if e not in units]

    qb = set()
    for u in units:
        qb |= bigrams(u)

    scored = []
    for f in FACTS:
        blob = f["text"] + f["topic"] + f["role"] + f["source"] + f["character"]
        fb = bigrams(blob)
        s = 0.0
        # ① 整词命中：原词权重高，同义词低一档
        s += 4.0 * sum(1 for u in units if u in blob)
        s += 1.2 * sum(1 for e in syn_only if e in blob)
        # ② 二元组覆盖率：短问题能命中，长句也不会被固定阈值挡在门外
        if qb:
            hit = len(qb & fb)
            s += 4.0 * hit / len(qb) + 0.6 * hit
        # ③ 同义词二元组兜底
        s += 0.4 * sum(1 for e in syn_only if bigrams(e) & fb)
        if s >= 1.8:
            scored.append((s, f))
    scored.sort(key=lambda x: -x[0])
    return [f for _, f in scored[:top]]

# ---------------- Harness ----------------
BANNED = ["保证到账", "一定退款", "自动退款通过", "承诺到账时间", "100% 准确"]

def harness(answer: str, sources: list):
    if not sources:
        # 无来源时如实拒答＝合规行为，不编造即通过
        return {"score": 85, "passed": True,
                "notes": ["无匹配来源", "如实拒答、不推测 +35", "未产生幻觉内容"]}
    score, notes = 50, []
    if sources:
        score += 25; notes.append("有来源证据 +25")
        if all(s["evidence_id"].startswith("f") for s in sources):
            score += 15; notes.append("来源带事实编号 +15")
    if 40 <= len(answer) <= 500:
        score += 10; notes.append("回答长度合规 +10")
    bad = [w for w in BANNED if w in answer]
    if bad:
        score -= 50; notes.append("触发红线用词：" + "、".join(bad) + " -50")
    passed = score >= 80 and not bad
    return {"score": max(0, min(100, score)), "passed": passed, "notes": notes}

# ---------------- 回答生成（模板 + 检索，不调用外部模型） ----------------
INTENT = [
    (["卡在哪", "等待", "空窗", "排检", "为什么慢", "多久没动", "慢", "拖", "卡住"], "签收→排检这段没有系统状态，是等待不可见的根因"),
    (["异常", "一包多单", "数量不符", "不符", "多单"], "异常件必须先暂停判定，由工单员拆单核对后闭环"),
    (["催问", "催件", "催", "回复客户", "状态解释", "解释"], "状态解释必须引用系统记录，客服不得凭印象答复"),
    (["口径", "完成", "对账", "到仓", "验收", "到账"], "三套「完成」口径互不一致，需分岗记录完成时间"),
    (["交接", "接手", "转交", "责任", "谁负责"], "交接以接手人确认接手为完成，仅发消息不算"),
    (["权限", "红线", "退款", "欺诈", "能不能自动", "授权", "自动判定", "自动"], "AI 只汇总与提示，审批与风险认定必须由人签核"),
    (["指标", "基线", "多少", "占比"], "指标需固定分子分母与统计周期，估计值不得当基线"),
    (["便签", "群", "补录", "现场说明"], "现场说明不随单交接，导致客服重复确认"),
    (["试点", "范围", "扩"], "首期只做一个品类试点，验收标准未达成不扩大范围"),
]

def compose(q: str, sources: list):
    if not sources:
        return "尚无记录。该问题在已归档的 35 条访谈事实中没有对应依据，建议补访后再回答——按口径，无来源不作答、不推测。"
    hit = None
    for kws, head in INTENT:
        if any(k in q for k in kws):
            hit = head
            break
    lines = []
    if hit:
        lines.append(f"结论：{hit}。")
    lines.append("依据已归档的访谈证据：")
    for s in sources:
        lines.append(f"· [{s['evidence_id']}]（{s['character']}·{s['role']}）{s['text']}")
    lines.append("边界：以上为访谈事实与既有资料，未量出的时长、未定义的统计口径不在这里给数值；涉及退款、欺诈认定与对外承诺，一律转人工签核。")
    return "\n".join(lines)

# ---------------- 应用 ----------------
app = FastAPI(title="退货验收与售后协同 · 调研智能体", version="1.0.0",
              description="Wiki 知识库 + RAG 检索 + Harness 合规校验 + 分层权限（训练数据）")

@app.post("/api/auth/register")
async def register(req: Request):
    b = await req.json()
    u = (b.get("username") or "").strip()
    p = b.get("password") or ""
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{2,19}", u):
        return err("用户名需字母开头，3–20 位字母数字下划线")
    if len(p) < 6:
        return err("密码至少 6 位")
    with db() as c:
        if c.execute("SELECT 1 FROM users WHERE username=?", (u,)).fetchone():
            return err("用户名已存在")
        c.execute("INSERT INTO users VALUES(?,?,?,?)", (u, sha(p), b.get("display_name") or u, "user"))
    audit(u, "register", "注册账号")
    return ok({"username": u, "token": make_token({"username": u, "display_name": b.get("display_name") or u, "role": "user"}),
               "user": {"username": u, "display_name": b.get("display_name") or u, "role": "user"}})

@app.post("/api/auth/login")
async def login(req: Request):
    b = await req.json()
    u, p = (b.get("username") or "").strip(), b.get("password") or ""
    row = db().execute("SELECT * FROM users WHERE username=?", (u,)).fetchone()
    if not row:
        return err("账号不存在（演示环境的自注册账号存在实例差异，可用内置 admin 登录）", 401)
    if row["password"] != sha(p):
        return err("用户名或密码错误", 401)
    tok = make_token({"username": u, "display_name": row["display_name"], "role": row["role"]})
    audit(u, "login", f"登录成功（{row['role']}）")
    return ok({"token": tok, "user": {"username": u, "display_name": row["display_name"], "role": row["role"]}})

@app.get("/api/kg/roles")
def kg_roles():
    return ok(ROLES)

@app.get("/api/kg/opportunities")
def kg_opportunities():
    return ok(OPPS)

@app.get("/api/kg/metrics")
def kg_metrics():
    return ok(METRICS)

@app.get("/api/rag/search")
def rag_search(request: Request, q: str = "", authorization: str | None = Header(default=None)):
    if not q.strip():
        return ok({"chunks": []})
    hits = retrieve(q, top=6)
    u = current_user(request, authorization)
    audit(u["username"] if u else "guest", "rag_search", q[:40])
    return ok({"chunks": [{"evidence_id": h["evidence_id"], "role": f'{h["character"]}·{h["role"]}',
                           "text": h["text"], "source": h["source"]} for h in hits]})

@app.post("/api/chat")
async def chat(req: Request, authorization: str | None = Header(default=None)):
    # 问答放开为匿名可用：未登录一律记为「访客」，登录仅用于管理后台
    u = current_user(req, authorization) or {"username": "访客"}
    b = await req.json()
    q = (b.get("question") or "").strip()
    if not q:
        return err("问题不能为空")
    srcs = retrieve(q, top=3)
    answer = compose(q, srcs)
    h = harness(answer, srcs)
    audit(u["username"], "chat", f"{q[:40]}｜Harness {h['score']} 分")
    return ok({"answer": answer, "harness": h, "sources": srcs,
               "source": "35 条访谈事实 + 四份项目资料" if srcs else "无匹配来源"})

@app.get("/api/admin/users")
def admin_users(request: Request, authorization: str | None = Header(default=None)):
    u = current_user(request, authorization)
    if not u or u["role"] != "admin":
        return err("需要管理员权限", 403)
    rows = db().execute("SELECT username,display_name,role FROM users ORDER BY role DESC,username").fetchall()
    return ok({"users": [dict(r) for r in rows]})

@app.post("/api/admin/users/{username}/role")
async def admin_set_role(username: str, req: Request, authorization: str | None = Header(default=None)):
    u = current_user(req, authorization)
    if not u or u["role"] != "admin":
        return err("需要管理员权限", 403)
    b = await req.json()
    role = b.get("role")
    if role not in ("admin", "user"):
        return err("角色仅支持 admin / user")
    if username == "admin" and role != "admin":
        return err("不能降级内置管理员")
    with db() as c:
        if not c.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            return err("用户不存在", 404)
        c.execute("UPDATE users SET role=? WHERE username=?", (role, username))
    audit(u["username"], "role_change", f"{username} → {role}")
    return ok({"username": username, "role": role})

@app.get("/api/admin/audit")
def admin_audit(request: Request, authorization: str | None = Header(default=None)):
    u = current_user(request, authorization)
    if not u or u["role"] != "admin":
        return err("需要管理员权限", 403)
    rows = db().execute("SELECT time,username,action,detail FROM audit ORDER BY id DESC LIMIT 60").fetchall()
    return ok({"records": [dict(r) for r in rows]})

@app.get("/api/stats")
def stats():
    return ok({"pid": os.getpid(), "facts": len(FACTS), "roles": len(ROLES), "opportunities": len(OPPS),
               "metrics": len(METRICS), "calibers": [10500, 9847, 9402],
               "max_diff": 1098})

@app.get("/")
def index():
    return FileResponse(BASE / "static" / "index.html")

app.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))

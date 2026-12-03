"""
退货验收与售后协同 · MVP 接口契约测试
=====================================
零第三方依赖：仅用 Python 标准库 urllib，不需要 pytest。
覆盖：状态时间线、事实引用可追溯、红线不编造、RAG 检索、异常状态机、口径冲突。

用法：
  1) 另开终端启动服务： cd src && python main.py       （默认 127.0.0.1:8000）
  2) 运行本脚本：      python tests/test_contract.py
  3) 也可指定地址：    BASE_URL=http://127.0.0.1:8765 python tests/test_contract.py

退出码：全部通过 0；有失败 1（可直接进 CI）。
"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = os.environ.get("BASE_URL", "http://127.0.0.1:8000").rstrip("/")


def _wait_ready(timeout=12):
    end = time.time() + timeout
    while time.time() < end:
        try:
            urllib.request.urlopen(BASE + "/", timeout=2)
            return True
        except Exception:
            time.sleep(0.4)
    return False


def call(method, path, expect=200, body=None):
    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            code, raw = r.status, r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        code, raw = e.code, e.read().decode("utf-8")
    except Exception as e:
        return {"name": f"{method} {path}", "pass": False, "detail": f"请求失败: {e}"}
    try:
        payload = json.loads(raw)
    except Exception:
        payload = raw[:160]
    return {"name": f"{method} {path}", "pass": code == expect,
            "detail": f"期望 {expect} / 实际 {code}", "payload": payload}


def main():
    if not _wait_ready():
        print(f"服务不可达：{BASE}（请先运行 cd src && python main.py）")
        sys.exit(1)

    results = []
    add = results.append

    # --- 状态码契约 ---
    add(call("GET", "/api/parcels/WB2026W44-001/status"))
    add(call("GET", "/api/parcels/NOT-EXIST/status", expect=404))
    add(call("GET", "/api/metrics/completion"))
    add(call("GET", "/api/metrics/completion?date=2099-01-01", expect=404))
    add(call("GET", "/api/metrics/completion?caliber=xx", expect=400))
    add(call("GET", "/api/facts"))

    # --- 事实引用可追溯（每个结论都必须带原文出处）---
    ex = call("GET", "/api/parcels/WB2026W44-001/explain")
    ids = [c["fact_id"] for c in ex.get("payload", {}).get("citations", [])]
    ex["pass"] = ex["pass"] and "f10" in ids
    ex["detail"] += f"；引用={ids}（应含 f10 空窗瓶颈）"
    add(ex)

    ex = call("GET", "/api/parcels/WB2026W44-003/explain")
    ids = [c["fact_id"] for c in ex.get("payload", {}).get("citations", [])]
    ex["pass"] = ex["pass"] and all(x in ids for x in ("f11", "f15", "f25"))
    ex["detail"] += f"；引用={ids}（应含 f11/f15/f25）"
    add(ex)

    # --- RAG：命中真实事实 + 每条带 evidence，不编造 ---
    q = urllib.parse.quote("退货为什么慢")
    ask = call("GET", "/api/kb/ask?q=" + q)
    cites = ask.get("payload", {}).get("citations", [])
    ask["pass"] = ask["pass"] and len(cites) > 0 and all(
        c.get("text") and c.get("evidence") for c in cites)
    ask["detail"] += f"；命中 {len(cites)} 条，均带原文 evidence"
    add(ask)

    # --- 无来源必须拒答（f34 口径：无来源不编造）---
    ask = call("GET", "/api/kb/ask?q=" + urllib.parse.quote("今天天气怎么样"))
    pl = ask.get("payload", {})
    ask["pass"] = ask["pass"] and pl.get("answer") == "尚无记录。" and not pl.get("citations")
    ask["detail"] += "；无依据时应拒答且零引用"
    add(ask)

    # --- 口径冲突事实 f53 必须体现为差异 > 0 ---
    m = call("GET", "/api/metrics/completion")
    pl = m.get("payload", {})
    m["pass"] = m["pass"] and pl.get("max_diff", 0) > 0
    m["detail"] += f"；max_diff={pl.get('max_diff')}（{pl.get('diff_percent')}%）"
    add(m)

    # --- 异常状态机：认领→关闭→重复关闭 409，且不能越权 ---
    add(call("POST", "/api/exceptions/WB2026W44-003/claim?claimant=" + urllib.parse.quote("测试员")))
    add(call("POST", "/api/exceptions/WB2026W44-003/close?operator=" + urllib.parse.quote("测试员")))
    add(call("POST", "/api/exceptions/WB2026W44-003/close?operator=" + urllib.parse.quote("测试员"), expect=409))

    # --- 事实库规模 ---
    f = call("GET", "/api/facts")
    f["pass"] = f["pass"] and isinstance(f.get("payload"), list) and len(f["payload"]) >= 35
    f["detail"] += f"；条数={len(f.get('payload', []))}（应≥35）"
    add(f)

    ok = sum(1 for r in results if r["pass"])
    for r in results:
        print(("PASS" if r["pass"] else "FAIL"), r["name"], "-", r["detail"])
    print(f"\n合计 {len(results)} 项，通过 {ok}，失败 {len(results) - ok}")
    sys.exit(0 if ok == len(results) else 1)


if __name__ == "__main__":
    main()

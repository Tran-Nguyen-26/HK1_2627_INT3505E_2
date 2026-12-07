"""
Đo các "pattern" và "anti-pattern" của GitHub REST API từ OpenAPI spec chính thức.

  curl -sL -o api.json https://raw.githubusercontent.com/github/rest-api-description/main/descriptions/api.github.com/api.github.com.json
  python3 analyze_github_api.py api.json            # in báo cáo
  python3 analyze_github_api.py api.json --json     # in JSON để đối chiếu

Mọi con số trong PHAN_TICH_GITHUB_API.md đến từ script này (đo trên spec GitHub v3 REST API 1.1.4).
Các heuristic (động từ trong URL, endpoint 'bật/tắt') được nêu rõ để người đọc tự đánh giá.
"""
import json
import re
import sys
from collections import Counter

METHODS = ("get", "post", "put", "patch", "delete")
# Động từ thường gặp ở cuối URL; chỉ xét POST/PUT. Đây là heuristic có chủ đích, không phải danh sách đầy đủ.
VERBS = {"merge", "rerun", "cancel", "approve", "dispatches", "lock", "unlock", "transfer", "archive", "enable",
         "disable", "rerun-failed-jobs", "force-cancel", "reopen", "test", "sync", "revoke", "accept", "decline",
         "check", "attempts", "mark", "dismiss", "restore", "regenerate", "regenerate-token", "pings", "tests"}


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def operations(spec):
    for path, item in spec["paths"].items():
        for method in METHODS:
            if method in item:
                yield path, method, item[method]


def param_names(op, item_params):
    names = []
    for p in list(item_params) + op.get("parameters", []):
        if "$ref" in p:
            names.append(p["$ref"].rsplit("/", 1)[-1])      # vd "per-page", "page", "cursor"
        else:
            names.append(p.get("name", ""))
    return names


def analyze(spec):
    ops = list(operations(spec))
    out = {"title": spec["info"]["title"], "version": spec["info"]["version"],
           "paths": len(spec["paths"]), "operations": len(ops),
           "by_method": dict(Counter(m for _, m, _ in ops))}

    # --- phân trang ------------------------------------------------------------
    offset, cursor, both = [], [], []
    for path, m, op in ops:
        names = {n.lower() for n in param_names(op, spec["paths"][path].get("parameters", []))}
        has_page = bool(names & {"page", "per-page", "per_page"})
        has_cursor = bool(names & {"after", "before", "cursor"})
        if has_page and has_cursor:
            both.append((m, path))
        elif has_page:
            offset.append((m, path))
        elif has_cursor:
            cursor.append((m, path))
    out["pagination"] = {"offset_only": len(offset), "cursor_only": len(cursor), "both": len(both),
                         "examples_cursor": [f"{m.upper()} {p}" for m, p in cursor[:4]]}

    # --- field mask / batch / idempotency-key / custom method kiểu ':' ----------------
    all_names = Counter()
    for path, m, op in ops:
        for n in param_names(op, spec["paths"][path].get("parameters", [])):
            all_names[n.lower()] += 1
    mask_names = {"fields", "field_mask", "fieldmask", "$select", "select", "partial"}
    out["field_mask_params"] = {n: c for n, c in all_names.items() if n in mask_names}
    out["idempotency_key_params"] = {n: c for n, c in all_names.items() if "idempotency" in n}
    out["batch_paths"] = [p for p in spec["paths"] if "batch" in p.lower()]
    out["colon_custom_method_paths"] = [p for p in spec["paths"] if re.search(r"[^/]:[a-z]", p)]

    # --- động từ trong URL (anti-pattern: nhét hành động vào đường dẫn) -------------------------
    verb_ops = []
    for path, m, op in ops:
        last = path.rstrip("/").rsplit("/", 1)[-1]
        if m in ("post", "put") and not last.startswith("{") and last in VERBS:
            verb_ops.append(f"{m.upper()} {path}")
    out["verb_in_url"] = {"count": len(verb_ops), "examples": verb_ops[:8]}

    # --- PUT dùng như "bật/tắt" (không có body) thay vì tạo/thay thế tài nguyên ------------------------
    put_no_body = [p for p, m, op in ops if m == "put" and "requestBody" not in op]
    out["put_without_body"] = {"count": len(put_no_body), "of_put": out["by_method"].get("put", 0),
                               "examples": [f"PUT {p}" for p in put_no_body[:6]]}

    # --- độ sâu phân cấp ---------------------------------------------------------------------------
    depths = {p: len([s for s in p.split("/") if s]) for p in spec["paths"]}
    params_depth = {p: len(re.findall(r"\{[^}]+\}", p)) for p in spec["paths"]}
    longest = sorted(depths, key=lambda p: (depths[p], len(p)), reverse=True)[:3]
    out["depth"] = {"max_segments": max(depths.values()), "paths_ge_7_segments": sum(1 for d in depths.values() if d >= 7),
                    "max_path_params": max(params_depth.values()),
                    "longest": longest}

    # --- tài nguyên bị tách đôi: collection lồng nhau, item lại ở cấp phẳng ---------------------------------
    comments = [p for p in spec["paths"] if "pulls" in p and "comments" in p]
    out["split_routes_example"] = {p: [m for m in METHODS if m in spec["paths"][p]]
                                   for p in comments if p.endswith(("/pulls/{pull_number}/comments",
                                                                     "/pulls/comments/{comment_id}"))}

    # --- 202 Accepted -------------------------------------------------------------------------------------
    accepted = [(m, p) for p, m, op in ops if "202" in op.get("responses", {})]
    out["accepted_202"] = {"count": len(accepted), "examples": [f"{m.upper()} {p}" for m, p in accepted[:6]],
                           "with_operations_resource": [p for _, p in accepted if "operations" in p.lower()]}

    # --- mã lỗi / header khai báo ---------------------------------------------------------------------
    codes = Counter()
    link_hdr = 0
    for _, _, op in ops:
        for code, resp in op.get("responses", {}).items():
            codes[code] += 1
            if "link" in {h.lower() for h in (resp.get("headers") or {})} or \
                    any("link" in str(h).lower() for h in (resp.get("headers") or {})):
                link_hdr += 1
    out["status_codes"] = {c: codes[c] for c in ("200", "201", "202", "204", "304", "400", "403", "404", "409", "422", "429")
                           if c in codes}
    out["responses_with_link_header"] = link_hdr

    # --- webhook & quan hệ ------------------------------------------------------------------------------
    webhooks = spec.get("webhooks") or spec.get("x-webhooks") or {}
    out["webhook_event_definitions"] = len(webhooks)
    out["association_paths"] = [p for p in spec["paths"]
                                if re.search(r"/(memberships|collaborators|invitations)/\{", p)][:6]
    out["rerun_or_cancel_paths"] = [p for p in spec["paths"] if p.endswith(("/rerun", "/cancel"))][:4]
    return out


def report(r):
    p = r["pagination"]
    print(f"{r['title']} {r['version']}: {r['paths']} paths, {r['operations']} operations {r['by_method']}")
    print("\n[Phân trang]")
    print(f"  chỉ page/per_page: {p['offset_only']} · chỉ cursor(after/before): {p['cursor_only']} · cả hai: {p['both']}")
    print(f"  ví dụ cursor: {p['examples_cursor']}")
    print("\n[Field mask / batch / Idempotency-Key / custom method kiểu ':']")
    print(f"  tham số kiểu field mask: {r['field_mask_params'] or 'KHÔNG CÓ'}")
    print(f"  Idempotency-Key: {r['idempotency_key_params'] or 'KHÔNG CÓ'}")
    print(f"  path có 'batch': {r['batch_paths'] or 'KHÔNG CÓ'}")
    print(f"  path dạng /x:action: {r['colon_custom_method_paths'] or 'KHÔNG CÓ'}")
    print("\n[Động từ trong URL]")
    v = r["verb_in_url"]
    print(f"  {v['count']} operation POST/PUT kết thúc bằng động từ; ví dụ:")
    for e in v["examples"]:
        print(f"    {e}")
    pn = r["put_without_body"]
    print(f"\n[PUT không có body] {pn['count']}/{pn['of_put']} PUT; ví dụ: {pn['examples']}")
    d = r["depth"]
    print(f"\n[Độ sâu] tối đa {d['max_segments']} đoạn, {d['paths_ge_7_segments']} path >= 7 đoạn, "
          f"tối đa {d['max_path_params']} tham số trong 1 path")
    for p_ in d["longest"]:
        print(f"    {p_}")
    print(f"  comment của PR bị tách đôi: {r['split_routes_example']}")
    a = r["accepted_202"]
    print(f"\n[202 Accepted] {a['count']} operation; có resource 'operations' để poll: {a['with_operations_resource'] or 'KHÔNG'}")
    for e in a["examples"]:
        print(f"    {e}")
    print(f"\n[Mã trạng thái khai báo] {r['status_codes']}")
    print(f"  response khai báo header Link: {r['responses_with_link_header']}")
    print(f"\n[Webhook] định nghĩa sự kiện trong spec: {r['webhook_event_definitions']}")
    print(f"[Association] {r['association_paths']}")
    print(f"[rerun/cancel] {r['rerun_or_cancel_paths']}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    result = analyze(load(sys.argv[1]))
    if "--json" in sys.argv:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        report(result)

#!/usr/bin/env python3
"""食物图库抓取脚本（Wikimedia Commons 唯一主源）。

可重跑用法（在仓库根目录执行）：

    # 1. 抓取第 0 号候选到暂存目录（不碰仓库里的图片）
    python tools/fetch_images.py fetch --ids hongshaorou,xiaolongbao
    python tools/fetch_images.py fetch --cand 1 --ids shaokao      # 换下一个候选

    # 2. 目视核对后接受（复制进 assets/foods/ 并写入 data/gallery.json）
    python tools/fetch_images.py accept --ids hongshaorou
    python tools/fetch_images.py reject --ids shaokao              # 记录退回并推进候选

    # 3. 生成 /tmp 下的核对用拼图（每张 6 碗菜）
    python tools/fetch_images.py sheets --ids ...

    # 4. 汇总报告
    python tools/fetch_images.py report

设计要点（都是实测踩坑得出的）：
- MediaWiki 必须带 User-Agent，否则直接 429。
- 任何两个 Commons 请求之间 >= 1.2s；429 退避 5s，最多 3 次；连续 3 次 429 暂停 60s。
- 校验文件头（JPEG/PNG）且 > 8KB，否则换下一个候选。
- 压缩：长边 <= 960，quality 82，单张 < 200KB。
- 许可取自 extmetadata 的 LicenseShortName / Artist（Artist 剥 HTML）；取不到写 unknown。
"""

from __future__ import annotations

import argparse
import html
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

UA = "foodbot/0.1 (astrbot plugin build; image gallery builder)"
API = "https://commons.wikimedia.org/w/api.php"
MIN_INTERVAL = 1.2      # 任意两次 Commons 请求的最小间隔（秒）
BACKOFF_ON_429 = 5.0    # 单次 429 的退避
MAX_429_RETRIES = 3     # 单请求最多重试次数
PAUSE_AFTER_STREAK = 60.0  # 连续 3 次 429 后暂停
MAX_CANDIDATES = 5      # gsrlimit，最多试 4 个（0..3）
MAX_BYTES = 200 * 1024
LONG_EDGE = 960
QUALITY = 82

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
ASSETS = ROOT / "assets" / "foods"
STAGE = Path("/tmp/stage")

_last_request = 0.0
_429_streak = 0


class Fatal(Exception):
    pass


def _throttle() -> None:
    global _last_request
    wait = MIN_INTERVAL - (time.monotonic() - _last_request)
    if wait > 0:
        time.sleep(wait)
    _last_request = time.monotonic()


def http_get(url: str, timeout: float = 60.0) -> bytes:
    """带节流 + 429 退避的 GET。"""
    global _429_streak
    last_err: Exception | None = None
    for attempt in range(MAX_429_RETRIES + 1):
        _throttle()
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read()
                _429_streak = 0
                return body
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                _429_streak += 1
                last_err = exc
                if _429_streak >= 3 * (attempt + 1):
                    pause = PAUSE_AFTER_STREAK
                else:
                    pause = BACKOFF_ON_429
                print(f"    [429] 第 {attempt + 1} 次，暂停 {pause:.0f}s", file=sys.stderr)
                time.sleep(pause)
                continue
            if exc.code in (404, 403):
                raise Fatal(f"HTTP {exc.code} for {url}") from exc
            last_err = exc
            time.sleep(2.0)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_err = exc
            time.sleep(2.0)
    raise Fatal(f"请求失败（重试已用尽）: {url} :: {last_err}")


def strip_html(raw: str) -> str:
    text = re.sub(r"<[^>]+>", " ", raw or "")
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:200]


def load_plan() -> list[dict]:
    with open(DATA / "dish_plan.json", encoding="utf-8") as fh:
        return json.load(fh)["items"]


def load_cursors() -> dict:
    STAGE.mkdir(parents=True, exist_ok=True)
    path = STAGE / "cursors.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}


def save_cursors(cur: dict) -> None:
    STAGE.mkdir(parents=True, exist_ok=True)
    (STAGE / "cursors.json").write_text(
        json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8"
    )


def _search(query: str) -> list[dict]:
    params = {
        "action": "query",
        "generator": "search",
        "gsrsearch": f"{query} filetype:bitmap",
        "gsrnamespace": "6",
        "gsrlimit": str(MAX_CANDIDATES),
        "prop": "imageinfo",
        "iiprop": "url|extmetadata",
        "iiurlwidth": "960",
        "format": "json",
    }
    url = f"{API}?{urllib.parse.urlencode(params)}"
    raw = http_get(url)
    payload = json.loads(raw.decode("utf-8"))
    pages = (payload.get("query") or {}).get("pages") or {}
    if isinstance(pages, dict):
        ordered = sorted(pages.values(), key=lambda p: p.get("index", 999))
    else:
        ordered = pages
    out = []
    for page in ordered:
        infos = page.get("imageinfo") or []
        if not infos:
            continue
        info = infos[0]
        meta = info.get("extmetadata") or {}
        out.append(
            {
                "title": page.get("title", ""),
                "thumb": info.get("thumburl") or info.get("url"),
                "license": (meta.get("LicenseShortName") or {}).get("value", "") or "",
                "artist": (meta.get("Artist") or {}).get("value", "") or "",
            }
        )
    return out


def _score(title: str, name: str, aliases: list[str]) -> int:
    low = title.lower()
    score = 0
    if name and name in title:
        score += 100
    # 中文名里任意连续两个字命中，说明搜索确实落到中文来源
    for i in range(len(name) - 1):
        if name[i : i + 2] in title:
            score += 15
            break
    for alias in aliases[:2]:
        tok = alias.lower().strip()
        if tok and tok in low:
            score += 40
    for bad in (".svg", ".tif", ".tiff", ".pdf", ".webm", ".ogv"):
        if low.endswith(bad):
            score -= 500
    return score


def compress(raw: bytes) -> tuple[bytes, int, int]:
    from PIL import Image

    with Image.open(io.BytesIO(raw)) as im:
        im.load()
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            bg = Image.new("RGB", im.size, (255, 255, 255))
            bg.paste(im, mask=im.split()[-1])
            im = bg
        else:
            im = im.convert("RGB")
        im.thumbnail((LONG_EDGE, LONG_EDGE), Image.LANCZOS)
        for q in (QUALITY, 78, 72, 66, 60):
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=q, optimize=True, progressive=True)
            data = buf.getvalue()
            if len(data) < MAX_BYTES:
                return data, im.width, im.height
        # 兜底：再缩一圈
        im.thumbnail((768, 768), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=70, optimize=True, progressive=True)
        data = buf.getvalue()
        if len(data) >= MAX_BYTES:
            raise Fatal(f"压缩后仍有 {len(data)} 字节，超过 200KB")
        return data, im.width, im.height


def is_image_bytes(raw: bytes) -> str | None:
    if raw[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if raw[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "webp"
    return None


def cmd_fetch(args) -> int:
    plan = {it["id"]: it for it in load_plan()}
    cursors = load_cursors()
    ids = args.ids or [it["id"] for it in plan.values()]
    STAGE.mkdir(parents=True, exist_ok=True)
    ok, fail = [], []
    for i, dish_id in enumerate(ids, 1):
        dish = plan.get(dish_id)
        if not dish:
            print(f"[{i}/{len(ids)}] 未知 id: {dish_id}")
            fail.append(dish_id)
            continue
        name = dish["name"]
        aliases = dish.get("aliases") or []
        cand = args.cand if args.cand is not None else cursors.get(dish_id, 0)
        queries = [name] + [a for a in aliases[:1]]
        print(f"[{i}/{len(ids)}] {name} ({dish_id}) 候选#{cand} 查询={queries[0]}")
        got = None
        for q in queries:
            try:
                results = _search(q)
            except Fatal as exc:
                print(f"    搜索失败: {exc}", file=sys.stderr)
                continue
            if not results:
                continue
            results.sort(key=lambda r: _score(r["title"], name, aliases), reverse=True)
            if cand >= len(results):
                print(f"    查询 {q!r} 只有 {len(results)} 个结果，候选#{cand} 越界")
                continue
            pick = results[cand]
            if _score(pick["title"], name, aliases) <= 0 and q != queries[0]:
                continue
            try:
                raw = http_get(pick["thumb"])
            except Fatal as exc:
                print(f"    下载失败 {pick['title']}: {exc}", file=sys.stderr)
                continue
            kind = is_image_bytes(raw)
            if not kind or kind not in ("jpeg", "png", "webp"):
                print(f"    非位图/文件头不符: {pick['title']} kind={kind}")
                continue
            if len(raw) < 8192:
                print(f"    文件过小 {len(raw)}B: {pick['title']}")
                continue
            try:
                data, w, h = compress(raw)
            except Exception as exc:  # noqa: BLE001
                print(f"    压缩失败 {pick['title']}: {exc}", file=sys.stderr)
                continue
            out = STAGE / f"{dish_id}.jpg"
            out.write_bytes(data)
            meta = {
                "dish_id": dish_id,
                "dish": name,
                "query": q,
                "cand": cand,
                "title": pick["title"],
                "license": pick["license"].strip() or "unknown",
                "author": strip_html(pick["artist"]) or "unknown",
                "source": "https://commons.wikimedia.org/wiki/"
                + urllib.parse.quote(pick["title"].replace(" ", "_")),
                "thumb": pick["thumb"],
                "width": w,
                "height": h,
                "bytes": len(data),
                "raw_bytes": len(raw),
            }
            (STAGE / f"{dish_id}.json").write_text(
                json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8"
            )
            got = meta
            break
        if got:
            ok.append(dish_id)
            print(
                f"    -> {got['title']} | {got['license']} | {got['width']}x{got['height']} | {got['bytes']}B"
            )
        else:
            fail.append(dish_id)
            print("    -> 无可用候选")
    print(f"\n本批成功 {len(ok)}，失败 {len(fail)}: {fail}")
    return 0 if ok else 1


def _load_gallery() -> dict:
    path = DATA / "gallery.json"
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {"version": 1, "items": {}}
    return {"version": 1, "items": {}}


def _save_gallery(gallery: dict) -> None:
    path = DATA / "gallery.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(gallery, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    json.loads(tmp.read_text(encoding="utf-8"))  # 自检可解析
    os.replace(tmp, path)


def cmd_accept(args) -> int:
    ASSETS.mkdir(parents=True, exist_ok=True)
    gallery = _load_gallery()
    n = 0
    for dish_id in args.ids:
        src = STAGE / f"{dish_id}.jpg"
        meta_path = STAGE / f"{dish_id}.json"
        if not src.exists() or not meta_path.exists():
            print(f"跳过 {dish_id}: 暂存文件不存在", file=sys.stderr)
            continue
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        filename = f"{dish_id}.jpg"
        dst = ASSETS / filename
        dst.write_bytes(src.read_bytes())
        gallery["items"][filename] = {
            "title": meta["title"],
            "license": meta["license"],
            "author": meta["author"],
            "source": meta["source"],
            "width": meta["width"],
            "height": meta["height"],
            "dish": meta["dish"],
        }
        n += 1
        print(f"接受 {meta['dish']} -> {filename} ({meta['bytes']}B)")
    _save_gallery(gallery)
    print(f"写入 gallery.json 共 {n} 条，累计 {len(gallery['items'])} 条")
    return 0


def cmd_reject(args) -> int:
    log_path = STAGE / "rejects.json"
    log = json.loads(log_path.read_text(encoding="utf-8")) if log_path.exists() else {}
    cursors = load_cursors()
    for dish_id in args.ids:
        meta_path = STAGE / f"{dish_id}.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
        log.setdefault(dish_id, []).append(
            {
                "title": meta.get("title"),
                "source": meta.get("source"),
                "reason": args.reason or "目视判定不是该菜品",
            }
        )
        cursors[dish_id] = int(meta.get("cand", cursors.get(dish_id, 0))) + 1
        print(f"退回 {dish_id} (候选#{meta.get('cand')}) -> {meta.get('title')}")
    log_path.write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
    save_cursors(cursors)
    return 0


def cmd_sheets(args) -> int:
    from PIL import Image, ImageDraw, ImageFont

    font_path = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"
    try:
        font = ImageFont.truetype(font_path, 26)
    except OSError:
        font = ImageFont.load_default()
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    tile, label_h = 420, 44
    per_sheet = 6
    files = [STAGE / f"{i}.jpg" for i in args.ids if (STAGE / f"{i}.jpg").exists()]
    plan = {it["id"]: it for it in load_plan()}
    for sheet_no in range(0, len(files), per_sheet):
        chunk = files[sheet_no : sheet_no + per_sheet]
        sheet = Image.new("RGB", (tile * 3, (tile + label_h) * 2), (24, 24, 24))
        draw = ImageDraw.Draw(sheet)
        for idx, path in enumerate(chunk):
            dish_id = path.stem
            name = plan.get(dish_id, {}).get("name", dish_id)
            with Image.open(path) as im:
                im = im.convert("RGB")
                im.thumbnail((tile, tile), Image.LANCZOS)
                x = (idx % 3) * tile + (tile - im.width) // 2
                y = (idx // 3) * (tile + label_h)
                sheet.paste(im, (x, y))
            lx = (idx % 3) * tile + 8
            ly = (idx // 3) * (tile + label_h) + tile + 6
            draw.text((lx, ly), f"{dish_id} / {name}", fill=(255, 235, 120), font=font)
            draw.rectangle(
                [
                    ((idx % 3) * tile, (idx // 3) * (tile + label_h)),
                    ((idx % 3) * tile + tile - 1, (idx // 3) * (tile + label_h) + tile + label_h - 1),
                ],
                outline=(70, 70, 70),
            )
        out = out_dir / f"sheet_{sheet_no // per_sheet:02d}.jpg"
        sheet.save(out, "JPEG", quality=88)
        print(out)
    return 0


def cmd_report(args) -> int:
    gallery = _load_gallery()
    items = gallery["items"]
    plan = load_plan()
    cur = load_cursors()
    have = set(items)

    def image_name(dish: dict) -> str:
        # dish_plan.json 里 "tieban niurou" 这类带空格的 id，落盘时归一化为下划线
        return dish["id"].replace(" ", "_") + ".jpg"

    missing = [it for it in plan if image_name(it) not in have]
    licenses: dict[str, int] = {}
    authors_unknown = 0
    total = 0
    for entry in items.values():
        licenses[entry["license"]] = licenses.get(entry["license"], 0) + 1
        if entry["author"] == "unknown":
            authors_unknown += 1
    total = sum((ASSETS / fn).stat().st_size for fn in items if (ASSETS / fn).exists())
    rejects_path = STAGE / "rejects.json"
    rejects = json.loads(rejects_path.read_text(encoding="utf-8")) if rejects_path.exists() else {}
    print(f"菜品总数: {len(plan)}")
    print(f"有图: {len(have)}   缺图: {len(missing)}")
    print(f"许可分布: {json.dumps(licenses, ensure_ascii=False, sort_keys=True)}")
    print(f"author 取不到(unknown): {authors_unknown}")
    print(f"总字节: {total}  平均: {total / max(len(have), 1):.0f}B  最大: {max((ASSETS / f).stat().st_size for f in have):}B")
    print(f"目视退回总数: {sum(len(v) for v in rejects.values())} 涉及菜品: {len(rejects)}")
    if missing:
        print("缺失清单: " + ", ".join(f"{m['name']}({m['id']})" for m in missing))
    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps(
                {
                    "plan_total": len(plan),
                    "have": len(have),
                    "missing": [{"id": m["id"], "name": m["name"]} for m in missing],
                    "licenses": licenses,
                    "authors_unknown": authors_unknown,
                    "total_bytes": total,
                    "avg_bytes": round(total / max(len(have), 1)),
                    "rejects": rejects,
                    "cursors": cur,
                },
                ensure_ascii=False,
                indent=1,
            ),
            encoding="utf-8",
        )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Wikimedia Commons 食物图抓取")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_fetch = sub.add_parser("fetch", help="抓取候选到 /tmp/stage")
    p_fetch.add_argument("--ids", help="逗号分隔的 dish id")
    p_fetch.add_argument("--cand", type=int, default=None, help="候选序号（默认读游标）")
    p_fetch.set_defaults(func=cmd_fetch)

    p_accept = sub.add_parser("accept", help="接受暂存图并登记许可")
    p_accept.add_argument("--ids", required=True)
    p_accept.set_defaults(func=cmd_accept)

    p_reject = sub.add_parser("reject", help="退回暂存图并推进候选")
    p_reject.add_argument("--ids", required=True)
    p_reject.add_argument("--reason", default="")
    p_reject.set_defaults(func=cmd_reject)

    p_sheets = sub.add_parser("sheets", help="生成核对拼图")
    p_sheets.add_argument("--ids", required=True)
    p_sheets.add_argument("--out", default="/tmp/sheets")
    p_sheets.set_defaults(func=cmd_sheets)

    p_report = sub.add_parser("report", help="汇总统计")
    p_report.add_argument("--json-out", default="")
    p_report.set_defaults(func=cmd_report)

    args = parser.parse_args()
    if getattr(args, "ids", None):
        args.ids = [x.strip() for x in args.ids.split(",") if x.strip()]
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

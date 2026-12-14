"""Local, offline extraction of the Barchart "Volatility & Greeks" table using RapidOCR.

Pipeline: preprocess (invert dark theme, upscale) -> OCR boxes -> group into rows by y ->
split at the "Strike" column -> read 7 numbers on each side.
The user always verifies the result in the Confirm step, so unreadable cells become None.
"""

import io
import re
from decimal import ROUND_DOWN, Decimal

import numpy as np
from PIL import Image, ImageOps

_engine = None
SCALE = 2
FIELDS = ["latest", "iv", "delta", "gamma", "theta", "vega", "iv_skew"]
NUM = re.compile(r"^[+\-−]?\d[\d,]*\.?\d*[%sS]?$")


def _engine_get():
    global _engine
    if _engine is None:
        from rapidocr_onnxruntime import RapidOCR

        _engine = RapidOCR()
    return _engine


def _prep(data: bytes) -> np.ndarray:
    img = Image.open(io.BytesIO(data)).convert("RGB")
    if np.asarray(img.convert("L")).mean() < 110:  # dark theme -> dark text on light
        img = ImageOps.invert(img)
    scale = SCALE if img.width < 2400 else 1
    if scale > 1:
        img = img.resize((int(img.width * scale), int(img.height * scale)), Image.Resampling.LANCZOS)
    return np.asarray(img)


def _tokens(result) -> list[dict]:
    """Flatten OCR boxes; split boxes that swallowed several numbers into separate tokens."""
    out = []
    for box, text, _conf in result or []:
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        x0, x1, yc = min(xs), max(xs), sum(ys) / 4
        parts = text.split()
        if not parts:
            continue
        total = sum(len(p) for p in parts) + len(parts) - 1
        cur = x0
        for p in parts:
            w = (x1 - x0) * len(p) / total
            out.append({"text": p, "x": cur + w / 2, "y": yc, "h": max(ys) - min(ys)})
            cur += w + (x1 - x0) / total
    return out


def _num(text: str):
    t = text.replace("−", "-").replace(",", "")
    if not NUM.match(t):
        return None
    t = t.rstrip("%sS")
    try:
        return float(t)
    except ValueError:
        return None


DECIMALS = {"latest": 2, "iv": 2, "delta": 4, "gamma": 4, "theta": 4, "vega": 4, "iv_skew": 2}


def _clip(field: str, v: float) -> float:
    """Barchart prints fixed decimals; an extra OCR digit is dropped rather than rounded."""
    q = Decimal(1).scaleb(-DECIMALS[field])
    return float(Decimal(repr(v)).quantize(q, rounding=ROUND_DOWN))


CONTRACT = re.compile(r"GC[FGHJKMNQUVXZ]\d{2}")


def _meta(toks: list[dict], header_y: float, med_h: float) -> dict:
    """Contract code (e.g. GCG27) and the futures price printed under the page title."""
    meta = {"contract": None, "futures": None}
    above = [t for t in toks if t["y"] < header_y]
    for t in above:
        m = CONTRACT.search(t["text"].upper())
        if m:
            meta["contract"] = m.group(0)
            title = t
            break
    else:
        return meta
    cands = [
        t for t in above
        if t["y"] > title["y"] and t["y"] - title["y"] < med_h * 5
        and (v := _num(t["text"])) is not None and v >= 500
    ]
    if cands:
        best = min(cands, key=lambda t: (t["y"], t["x"]))
        meta["futures"] = _num(best["text"])
    return meta


def extract_table(data: bytes) -> tuple[list[dict], dict]:
    """Returns (rows, meta). meta = {contract, futures}, either may be None if not readable."""
    toks = _tokens(_engine_get()(_prep(data))[0])
    if not toks:
        raise ValueError("OCR found no text in the image")

    strike_hdr = [t for t in toks if t["text"].lower().startswith("strike")]
    if not strike_hdr:
        raise ValueError(
            "Could not find the 'Strike' column header - crop the screenshot to include the table header"
        )
    sx, sy = strike_hdr[0]["x"], strike_hdr[0]["y"]

    # group tokens below the header into rows
    med_h = sorted(t["h"] for t in toks)[len(toks) // 2]
    body = sorted((t for t in toks if t["y"] > sy + med_h), key=lambda t: t["y"])
    rows, cur = [], []
    for t in body:
        if cur and t["y"] - cur[-1]["y"] > med_h * 0.6:
            rows.append(cur)
            cur = []
        cur.append(t)
    if cur:
        rows.append(cur)

    table = []
    for row in rows:
        row.sort(key=lambda t: t["x"])
        strike_tok = min(
            (t for t in row if (v := _num(t["text"])) is not None and v >= 100),
            key=lambda t: abs(t["x"] - sx),
            default=None,
        )
        if not strike_tok or abs(strike_tok["x"] - sx) > 120:
            continue
        left = [
            _num(t["text"])
            for t in row
            if t["x"] < strike_tok["x"] and "/" not in t["text"]
        ]
        right = [
            _num(t["text"])
            for t in row
            if t["x"] > strike_tok["x"] and "/" not in t["text"]
        ]
        left = [v for v in left if v is not None][-7:]
        right = [v for v in right if v is not None][:7]
        if len(left) < 7 and len(right) < 7:
            continue

        def side(vals):
            if len(vals) != 7:
                return {k: None for k in FIELDS}
            return {k: _clip(k, v) for k, v in zip(FIELDS, vals)}

        table.append(
            {"strike": _num(strike_tok["text"]), "call": side(left), "put": side(right)}
        )
    if not table:
        raise ValueError("Header found but no data rows could be read")
    return table, _meta(toks, sy, med_h)

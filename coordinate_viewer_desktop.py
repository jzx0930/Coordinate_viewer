# coordinate_viewer_desktop.py
# 座標檢視器（桌面版）— PyQt5 + pyqtgraph，為大量點即時互動而生
# 執行: python coordinate_viewer_desktop.py
#
# 功能對齊網頁版：
#   座標檢視器：多 CSV 合併 + 各檔分頁；高對比無紅色配色；翻轉到背面(X鏡像)、
#     逆時針旋轉；點圖/點表格列鎖定並放大置中(紅圈+編號)；滾輪以游標為中心縮放、
#     拖曳平移；全部顯示/隱藏；依序隱藏動畫；DrillDataSet 排序。
#   量測檔分析：解析量測原始檔→資料表；X/Y 量測中心分布圖（旋轉、鎖定、依編號標註）；
#     超規標紅（X/Y中心=量測−CAD；間距/高度=量測−平均；各設上下限）。
#   第三張疊合圖：彩色座標檢視器 + 超規紅點（自動對齊兩座標系，含鏡像偵測）。

import csv
import io
import math
import os
import re
import sys

import numpy as np
import pandas as pd
from PyQt5 import QtCore, QtGui, QtWidgets
import pyqtgraph as pg

pg.setConfigOptions(antialias=False, background="#1f2125", foreground="#c8ccd0")

FOCUS_ZOOM = 8.0
HIDE_INTERVAL_MS = 250


# ===================== 純資料函式 =====================
def make_palette(n):
    import colorsys
    n = max(int(n), 1)
    cols = []
    for i in range(n):
        h = (i * 0.6180339887) % 1.0
        h = 0.06 + h * 0.86
        s = 0.55 if i % 3 == 2 else 0.78
        v = 0.97 if i % 2 == 0 else 0.74
        r, g, b = colorsys.hsv_to_rgb(h, s, v)
        cols.append("#%02x%02x%02x" % (int(r * 255), int(g * 255), int(b * 255)))
    return cols


def find_xy_columns(df):
    lower = {str(c).strip().lower(): c for c in df.columns}
    x_col = y_col = None
    for key in ("x", "x座標", "x_coord", "px", "pixel_x"):
        if key in lower:
            x_col = lower[key]
            break
    for key in ("y", "y座標", "y_coord", "py", "pixel_y"):
        if key in lower:
            y_col = lower[key]
            break
    if x_col is None or y_col is None:
        numeric = df.select_dtypes(include="number").columns.tolist()
        if x_col is None and numeric:
            x_col = numeric[0]
        if y_col is None:
            for c in numeric:
                if c != x_col:
                    y_col = c
                    break
    return x_col, y_col


def read_csv(path):
    with open(path, "rb") as fh:
        raw = fh.read()
    for enc in ("utf-8-sig", "utf-8", "big5", "cp950", "gbk", "latin-1"):
        try:
            return pd.read_csv(io.BytesIO(raw), encoding=enc)
        except (UnicodeDecodeError, pd.errors.ParserError):
            continue
    return pd.read_csv(io.BytesIO(raw), encoding="latin-1", engine="python")


def _xform(x, y, flip=False, rot_deg=0.0):
    if flip:
        x = -x
    th = math.radians(rot_deg)
    c, s = math.cos(th), math.sin(th)
    return x * c - y * s, x * s + y * c


def _basename(s):
    s = str(s).replace("\\", "/").split("/")[-1].strip().lower()
    if s.endswith(".csv"):
        s = s[:-4]
    return s


def parse_drill_order(path):
    with open(path, "rb") as fh:
        raw = fh.read()
    for enc in ("utf-8-sig", "utf-8", "big5", "cp950", "latin-1"):
        for sep in (None, ",", "\t"):
            try:
                d = pd.read_csv(io.BytesIO(raw), encoding=enc, sep=sep,
                                engine="python")
            except Exception:  # noqa: BLE001
                continue
            col = None
            for c in d.columns:
                cl = str(c).lower()
                if "arrayname" in cl or "filepath" in cl:
                    col = c
                    if "arrayname" in cl:
                        break
            if col is not None and len(d) > 0:
                return [_basename(v) for v in d[col].tolist()]
    return []


def _read_excel_rows(path):
    """讀 .xlsx/.xls 成一格一格的字串二維陣列（與 CSV 的 rows 結構一致）。"""
    try:
        xl = pd.read_excel(path, header=None, dtype=object, sheet_name=0)
    except Exception:  # noqa: BLE001
        return []
    return [["" if pd.isna(v) else str(v) for v in r]
            for r in xl.values.tolist()]


def parse_measurement_file(path):
    ext = os.path.splitext(path)[1].lower()
    if ext in (".xlsx", ".xlsm", ".xls"):
        rows = _read_excel_rows(path)
    else:
        raw = open(path, "rb").read()
        text = None
        for enc in ("utf-16", "utf-16-le", "utf-8-sig",
                    "utf-8", "big5", "cp950"):
            try:
                text = raw.decode(enc)
                break
            except Exception:  # noqa: BLE001
                continue
        if text is None:
            text = raw.decode("latin-1")
        # 自動判斷分隔符號：原始台超檔用 Tab；被 Excel 另存過的用逗號
        delim = "\t" if "\t" in text else ","
        rows = list(csv.reader(io.StringIO(text), delimiter=delim))

    def _num(s):
        try:
            return float(str(s).strip())
        except Exception:  # noqa: BLE001
            return None

    kw = ("中心座標", "半徑", "間距", "高度")
    order, data = [], {}
    for row in rows:
        i, n = 0, len(row)
        while i < n:
            cell = (row[i] or "").strip()
            if any(k in cell for k in kw) and ":" in cell and i + 5 < n:
                feat, item = cell.split(":", 1)
                feat, item = feat.strip(), item.strip()
                if feat not in data:
                    data[feat] = {}
                    order.append(feat)
                data[feat][item] = (_num(row[i + 1]), _num(row[i + 2]),
                                    _num(row[i + 5]))
                i += 6
            else:
                i += 1
    header = ["矩形編號",
              "X中心座標(量測值)", "X中心座標(CAD值)", "X中心座標(量測值-CAD值)",
              "Y中心座標(量測值)", "Y中心座標(CAD值)", "Y中心座標(量測值-CAD值)",
              "間距(量測值)", "間距(CAD值)", "間距(量測值-CAD值)",
              "高度(量測值)", "高度(CAD值)", "高度(量測值-CAD值)"]
    items = ["X 中心座標", "Y 中心座標", "間距", "高度"]
    out = []
    for feat in order:
        if not feat.startswith("矩形"):
            continue
        m = re.findall(r"\d+", feat)
        r = [int(m[0]) if m else feat]
        for it in items:
            v = data[feat].get(it)
            r += list(v) if v else [None, None, None]
        out.append(r)
    df = pd.DataFrame(out, columns=header)
    # 依矩形編號由小到大排序（不管原始檔怎麼排都一致）
    key = pd.to_numeric(df["矩形編號"], errors="coerce")
    df = (df.assign(_k=key)
            .sort_values("_k", kind="stable", na_position="last")
            .drop(columns="_k").reset_index(drop=True))
    return df


def diagnose_meas(path):
    """量測檔解析不出資料時，回傳一段人看得懂的可能原因。"""
    ext = os.path.splitext(path)[1].lower()
    if ext in (".xlsx", ".xlsm", ".xls"):
        rows = _read_excel_rows(path)
        if not rows:
            return ("無法讀取這個 Excel 檔（請確認是有效的 .xlsx，"
                    "且已安裝 openpyxl 套件）。")
        text = "\n".join("\t".join(r) for r in rows)
    else:
        try:
            raw = open(path, "rb").read()
        except Exception as e:  # noqa: BLE001
            return f"無法讀取檔案：{e}"
        text = None
        for enc in ("utf-16", "utf-16-le", "utf-8-sig",
                    "utf-8", "big5", "cp950"):
            try:
                text = raw.decode(enc)
                break
            except Exception:  # noqa: BLE001
                continue
        if text is None:
            return "檔案編碼無法辨識（不是 UTF-16／UTF-8／Big5）。"
    kw = ("中心座標", "半徑", "間距", "高度")
    if "矩形" not in text:
        if any(k in text for k in kw):
            return ("檔案裡沒有『矩形』這個特徵名稱（可能只有圓或其他命名）；"
                    "量測分析目前只處理「矩形 N: …」格式的資料。")
        return ("這看起來不是台超量測原始檔——找不到「矩形」與"
                "「中心座標／間距／高度」等欄位。\n"
                "請確認上傳的是『量測原始檔』，而不是座標 CSV、"
                "DrillDataSet 或已整理過的表格。")
    if not any(k in text for k in kw):
        return "有「矩形」但找不到「中心座標／間距／高度」數值欄位。"
    return ("找到「矩形」也找到量測欄位，但欄位切不出來——"
            "可能分隔符號不是 Tab 也不是逗號，或檔案結構與台超原始檔不同。")


def _cluster_blocks(x, y, nb=64, min_frac=0.02):
    """用格點 8-連通把點雲分成數個區塊（面板），濾掉很小的離群塊。
    回傳 list，每塊含 px/py（點座標）、cx/cy 質心、x/ylo、x/yhi 外框。"""
    from collections import deque
    x = np.asarray(x, float)
    y = np.asarray(y, float)
    ok = ~(np.isnan(x) | np.isnan(y))
    x2, y2 = x[ok], y[ok]
    if len(x2) == 0:
        return []
    x0, x1 = x2.min(), x2.max()
    y0, y1 = y2.min(), y2.max()
    gx = np.clip(((x2 - x0) / (x1 - x0 + 1e-9) * nb).astype(int), 0, nb - 1)
    gy = np.clip(((y2 - y0) / (y1 - y0 + 1e-9) * nb).astype(int), 0, nb - 1)
    occ = np.zeros((nb, nb), bool)
    occ[gx, gy] = True
    label = -np.ones((nb, nb), int)
    cid = 0
    for i in range(nb):
        for j in range(nb):
            if occ[i, j] and label[i, j] < 0:
                q = deque([(i, j)])
                label[i, j] = cid
                while q:
                    a, b = q.popleft()
                    for da in (-1, 0, 1):
                        for db in (-1, 0, 1):
                            na, nbj = a + da, b + db
                            if 0 <= na < nb and 0 <= nbj < nb \
                                    and occ[na, nbj] and label[na, nbj] < 0:
                                label[na, nbj] = cid
                                q.append((na, nbj))
                cid += 1
    if cid == 0:
        return []
    comp = label[gx, gy]                      # 每個點的元件編號
    tot = len(x2)
    blocks = []
    for kk in range(cid):
        m = comp == kk
        if m.sum() < max(5, min_frac * tot):  # 濾掉離群小塊
            continue
        bx, by = x2[m], y2[m]
        blocks.append(dict(px=bx, py=by,
                           cx=float(bx.mean()), cy=float(by.mean()),
                           xlo=float(bx.min()), xhi=float(bx.max()),
                           ylo=float(by.min()), yhi=float(by.max())))
    return blocks


def _block_map(mblk, cblk, nb=24):
    """建立「量測區塊 → 座標檢視器區塊」的外框線性映射 + 區塊內鏡像判斷。"""
    mxlo, mxhi = mblk["xlo"], mblk["xhi"]
    mylo, myhi = mblk["ylo"], mblk["yhi"]
    cxlo, cxhi = cblk["xlo"], cblk["xhi"]
    cylo, cyhi = cblk["ylo"], cblk["yhi"]
    asx = (cxhi - cxlo) / (mxhi - mxlo) if mxhi > mxlo else 1.0
    asy = (cyhi - cylo) / (myhi - mylo) if myhi > mylo else 1.0

    def base(x, y):
        return (x - mxlo) * asx + cxlo, (y - mylo) * asy + cylo

    def cells(xs, ys):
        gx = np.clip(((xs - cxlo) / (cxhi - cxlo + 1e-9) * nb).astype(int),
                     0, nb - 1)
        gy = np.clip(((ys - cylo) / (cyhi - cylo + 1e-9) * nb).astype(int),
                     0, nb - 1)
        return set(zip(np.atleast_1d(gx).tolist(), np.atleast_1d(gy).tolist()))

    cvc = cells(cblk["px"], cblk["py"])
    bx, by = base(mblk["px"], mblk["py"])
    best = ((False, False), -1.0)
    for fx in (False, True):
        for fy in (False, True):
            mx = (cxlo + cxhi) - bx if fx else bx
            my = (cylo + cyhi) - by if fy else by
            iou = len(cells(mx, my) & cvc) / max(len(cells(mx, my) | cvc), 1)
            if iou > best[1]:
                best = ((fx, fy), iou)
    mirx, miry = best[0]

    def f(x, y):
        mx, my = base(x, y)
        if mirx:
            mx = (cxlo + cxhi) - mx
        if miry:
            my = (cylo + cyhi) - my
        return mx, my
    return f


def _match_panels(mb, cb):
    """把量測區塊與 CV 區塊用正規化質心最近鄰配對，回傳(各塊 map, 各量測塊質心)。"""
    def norm(blocks):
        cx = np.array([b["cx"] for b in blocks])
        cy = np.array([b["cy"] for b in blocks])

        def nz(a):
            lo, hi = a.min(), a.max()
            return (a - lo) / (hi - lo) if hi > lo else a * 0.0
        return np.c_[nz(cx), nz(cy)]

    nm, nc = norm(mb), norm(cb)
    used, maps, centers = set(), [], []
    for i in range(len(mb)):
        best, bd = -1, 1e18
        for j in range(len(cb)):
            if j in used:
                continue
            d = float(((nm[i] - nc[j]) ** 2).sum())
            if d < bd:
                bd, best = d, j
        used.add(best)
        maps.append(_block_map(mb[i], cb[best]))
        centers.append((mb[i]["cx"], mb[i]["cy"]))
    return maps, centers


def _align_global(meas_x, meas_y, cvx, cvy):
    """整體外框對齊（單一 bounding box + 一次鏡像判斷）。分面板不成立時的後備。"""
    def rng(a):
        return float(np.percentile(a, 2)), float(np.percentile(a, 98))

    mxlo, mxhi = rng(meas_x)
    mylo, myhi = rng(meas_y)
    cxlo, cxhi = rng(cvx)
    cylo, cyhi = rng(cvy)
    asx = (cxhi - cxlo) / (mxhi - mxlo) if mxhi > mxlo else 1.0
    asy = (cyhi - cylo) / (myhi - mylo) if myhi > mylo else 1.0
    bx = (meas_x - mxlo) * asx + cxlo
    by = (meas_y - mylo) * asy + cylo
    x0, x1 = cvx.min(), cvx.max()
    y0, y1 = cvy.min(), cvy.max()
    nb = 40

    def cells(xs, ys):
        gx = np.clip(((xs - x0) / (x1 - x0 + 1e-9) * nb).astype(int), 0, nb - 1)
        gy = np.clip(((ys - y0) / (y1 - y0 + 1e-9) * nb).astype(int), 0, nb - 1)
        return set(zip(gx.tolist(), gy.tolist()))

    cvc = cells(cvx, cvy)
    best = ((False, False), -1.0)
    for fx in (False, True):
        for fy in (False, True):
            mx = (cxlo + cxhi) - bx if fx else bx
            my = (cylo + cyhi) - by if fy else by
            iou = len(cells(mx, my) & cvc) / max(len(cells(mx, my) | cvc), 1)
            if iou > best[1]:
                best = ((fx, fy), iou)
    mirx, miry = best[0]

    def f(x, y):
        mx = (x - mxlo) * asx + cxlo
        my = (y - mylo) * asy + cylo
        if mirx:
            mx = (cxlo + cxhi) - mx
        if miry:
            my = (cylo + cyhi) - my
        return mx, my
    return f


def align_measurement_to_cv(meas_x, meas_y, cvx, cvy):
    """量測座標 → 座標檢視器座標。兩邊都是多塊面板且塊數相同時分面板各自對齊，
    否則退回整體外框對齊。"""
    meas_x = np.asarray(meas_x, float)
    meas_y = np.asarray(meas_y, float)
    cvx = np.asarray(cvx, float)
    cvy = np.asarray(cvy, float)
    if not (len(meas_x) and len(cvx)):
        return lambda x, y: (x, y)
    mb = _cluster_blocks(meas_x, meas_y)
    cb = _cluster_blocks(cvx, cvy)
    if len(mb) >= 2 and len(mb) == len(cb):
        maps, centers = _match_panels(mb, cb)
        mc = np.array(centers, float)

        def f(x, y):
            k = int(np.argmin((mc[:, 0] - x) ** 2 + (mc[:, 1] - y) ** 2))
            return maps[k](x, y)
        return f
    return _align_global(meas_x, meas_y, cvx, cvy)


def register_meas_to_cv(mx, my, hx, hy, cell=0.065, sample=8000, astep=3,
                        iters=10):
    """自動配準：量測點與座標檢視器孔為同尺度，找剛體轉換（旋轉+水平翻轉+平移）
    讓最多量測點落在孔上。流程：粗搜角度/翻轉 → 細格點 → ICP 最小平方收尾。
    回傳 dict：T(x,y)->(cx,cy) 轉換、frac 擬合率、deg 角度、flip 是否水平翻轉。"""
    mx = np.asarray(mx, float)
    my = np.asarray(my, float)
    ok = ~(np.isnan(mx) | np.isnan(my))
    mx, my = mx[ok], my[ok]
    hx = np.asarray(hx, float)
    hy = np.asarray(hy, float)
    hok = ~(np.isnan(hx) | np.isnan(hy))
    hx, hy = hx[hok], hy[hok]
    if len(mx) < 3 or len(hx) < 3:
        return None
    x0, y0 = hx.min() - cell, hy.min() - cell
    nx = int((hx.max() - x0) / cell) + 3
    ny = int((hy.max() - y0) / cell) + 3
    gx = ((hx - x0) / cell).astype(int)
    gy = ((hy - y0) / cell).astype(int)
    occ = np.zeros((nx, ny), bool)
    occ[gx, gy] = True
    d = occ.copy()
    d[1:, :] |= occ[:-1, :]
    d[:-1, :] |= occ[1:, :]
    o = d.copy()
    o[:, 1:] |= d[:, :-1]
    o[:, :-1] |= d[:, 1:]
    occd = o                       # 膨脹後的佔用格（粗搜計分用）
    cidx = -np.ones((nx, ny), int)
    cidx[gx, gy] = np.arange(len(hx))   # 每格對應的孔索引（ICP 找最近孔用）

    def count(rx, ry):
        jx = ((rx - x0) / cell).astype(int)
        jy = ((ry - y0) / cell).astype(int)
        m = (jx >= 0) & (jx < nx) & (jy >= 0) & (jy < ny)
        return int(occd[jx[m], jy[m]].sum())

    def nearest(cx, cy):
        jx = ((cx - x0) / cell).astype(int)
        jy = ((cy - y0) / cell).astype(int)
        bd = np.full(len(cx), np.inf)
        bi = np.full(len(cx), -1, int)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                ax = np.clip(jx + dx, 0, nx - 1)
                ay = np.clip(jy + dy, 0, ny - 1)
                hi = cidx[ax, ay]
                has = hi >= 0
                hh = np.where(has, hi, 0)
                dd = np.where(has, (hx[hh] - cx) ** 2 + (hy[hh] - cy) ** 2,
                              np.inf)
                u = dd < bd
                bd[u] = dd[u]
                bi[u] = hi[u]
        return bi, bd

    if len(mx) > sample:
        sub = np.linspace(0, len(mx) - 1, sample).astype(int)
        smx, smy = mx[sub], my[sub]
    else:
        smx, smy = mx, my
    mcx, mcy = mx.mean(), my.mean()
    hcx, hcy = hx.mean(), hy.mean()
    # 粗搜：水平翻轉 × 旋轉角（每 astep 度）
    best = None
    for flip in (False, True):
        s_ = -1.0 if flip else 1.0
        X = s_ * (smx - mcx)
        Y = smy - mcy
        for deg in range(0, 360, astep):
            th = math.radians(deg)
            c, s = math.cos(th), math.sin(th)
            cc = count(X * c - Y * s + hcx, X * s + Y * c + hcy)
            if best is None or cc > best[0]:
                best = (cc, deg, flip)
    _, deg0, flip = best
    sx = -1.0 if flip else 1.0
    X = sx * (smx - mcx)
    Y = smy - mcy
    # 細格點：角度 ±2°（0.05°）+ 微平移 ±0.6mm，取得足夠精準的起點給 ICP
    ref = (-1, float(deg0), 0.0, 0.0)
    for ddeg in np.arange(deg0 - 2, deg0 + 2.01, 0.05):
        th = math.radians(ddeg)
        c, s = math.cos(th), math.sin(th)
        bx, by = X * c - Y * s, X * s + Y * c
        for ex in np.arange(-0.6, 0.61, 0.3):
            for ey in np.arange(-0.6, 0.61, 0.3):
                cc = count(bx + hcx + ex, by + hcy + ey)
                if cc > ref[0]:
                    ref = (cc, ddeg, ex, ey)
    _, ddeg, ex, ey = ref
    th = math.radians(ddeg)
    R = np.array([[math.cos(th), -math.sin(th)],
                  [math.sin(th),  math.cos(th)]])
    S = np.stack([sx * (mx - mcx), my - mcy])   # 2xN 來源點（含翻轉、置中）
    t = np.array([hcx + ex, hcy + ey])
    tol2 = cell ** 2                            # 容差＝半孔距（只配到正確孔）
    for _ in range(iters):
        P = R @ S + t[:, None]
        bi, bd = nearest(P[0], P[1])
        good = (bi >= 0) & (bd < tol2)
        if int(good.sum()) < 10:
            break
        Sg = S[:, good]
        Qg = np.stack([hx[bi[good]], hy[bi[good]]])
        sc = Sg.mean(1, keepdims=True)
        qc = Qg.mean(1, keepdims=True)
        H = (Sg - sc) @ (Qg - qc).T
        U, _, Vt = np.linalg.svd(H)
        Rn = Vt.T @ U.T
        if np.linalg.det(Rn) < 0:
            Vt[-1] *= -1
            Rn = Vt.T @ U.T
        R = Rn
        t = qc[:, 0] - R @ sc[:, 0]
    P = R @ S + t[:, None]
    bi, bd = nearest(P[0], P[1])
    frac = float(((bi >= 0) & (bd < cell ** 2)).mean())
    fdeg = math.degrees(math.atan2(R[1, 0], R[0, 0]))

    def T(x, y):
        s2 = np.stack([sx * (np.asarray(x, float) - mcx),
                       np.asarray(y, float) - mcy])
        p = R @ s2 + t[:, None] if s2.ndim > 1 else R @ s2 + t
        return (p[0], p[1])

    return {"T": T, "frac": frac, "deg": float(fdeg), "flip": bool(flip)}


def register_meas_panels(mx, my, hx, hy, anchors, cell=0.065, iters=15):
    """分面板錨點配準：整體配準取旋轉/翻轉，再把量測分成數個面板，
    每個面板用它自己的錨點（量測點↔孔）鎖定初始位置後 ICP 收斂。
    anchors: [(ax, ay, cvx, cvy), ...] 各為一個面板的錨點（量測原始座標 ↔ 孔座標）。
    回傳 T(x,y)：依點所屬面板套用對應剛體轉換。無錨點時退回整體配準。"""
    mx = np.asarray(mx, float)
    my = np.asarray(my, float)
    hx = np.asarray(hx, float)
    hy = np.asarray(hy, float)
    g = register_meas_to_cv(mx, my, hx, hy)
    if not anchors or g is None:
        return g["T"] if g else (lambda x, y: (np.asarray(x), np.asarray(y)))
    deg, flip = g["deg"], g["flip"]
    sx = -1.0 if flip else 1.0
    th = math.radians(deg)
    R0 = np.array([[math.cos(th), -math.sin(th)],
                   [math.sin(th),  math.cos(th)]])
    x0, y0 = hx.min() - cell, hy.min() - cell
    nx = int((hx.max() - x0) / cell) + 3
    ny = int((hy.max() - y0) / cell) + 3
    cidx = -np.ones((nx, ny), int)
    cidx[((hx - x0) / cell).astype(int),
         ((hy - y0) / cell).astype(int)] = np.arange(len(hx))

    def nearest(cx, cy):
        jx = ((cx - x0) / cell).astype(int)
        jy = ((cy - y0) / cell).astype(int)
        bd = np.full(len(cx), np.inf)
        bi = np.full(len(cx), -1, int)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                ax_ = np.clip(jx + dx, 0, nx - 1)
                ay_ = np.clip(jy + dy, 0, ny - 1)
                hi = cidx[ax_, ay_]
                has = hi >= 0
                hh = np.where(has, hi, 0)
                dd = np.where(has, (hx[hh] - cx) ** 2 + (hy[hh] - cy) ** 2,
                              np.inf)
                u = dd < bd
                bd[u] = dd[u]
                bi[u] = hi[u]
        return bi, bd

    occ = cidx >= 0

    def count_occ(rx, ry):
        jx = ((rx - x0) / cell).astype(int)
        jy = ((ry - y0) / cell).astype(int)
        m = (jx >= 0) & (jx < nx) & (jy >= 0) & (jy < ny)
        return int(occ[jx[m], jy[m]].sum())

    def block_map(b, anc):
        """以錨點為軸心：平移由錨點釘死，旋轉角由該面板自己搜尋
        （不依賴整體配準的角度，避免『錨點與自動旋轉矛盾』），再 ICP 收斂。"""
        ax, ay, qx, qy = anc
        px, py = b["px"], b["py"]
        if len(px) > 3000:
            sub = np.linspace(0, len(px) - 1, 3000).astype(int)
            spx, spy = px[sub], py[sub]
        else:
            spx, spy = px, py
        # 以錨點為軸心，「翻轉 × 旋轉角」都由該面板自己搜尋
        best = (-1, 0.0, sx)
        for fsx in (1.0, -1.0):
            Xs = fsx * (spx - ax)
            Ys = spy - ay
            for dg in np.arange(0.0, 360.0, 1.0):
                thh = math.radians(dg)
                c, s = math.cos(thh), math.sin(thh)
                cc = count_occ(Xs * c - Ys * s + qx, Xs * s + Ys * c + qy)
                if cc > best[0]:
                    best = (cc, dg, fsx)
        dg0, bsx = best[1], best[2]
        Xs = bsx * (spx - ax)
        Ys = spy - ay
        for dg in np.arange(dg0 - 1.5, dg0 + 1.5, 0.05):
            thh = math.radians(dg)
            c, s = math.cos(thh), math.sin(thh)
            cc = count_occ(Xs * c - Ys * s + qx, Xs * s + Ys * c + qy)
            if cc > best[0]:
                best = (cc, dg, bsx)
        thh = math.radians(best[1])
        bsx = best[2]
        R = np.array([[math.cos(thh), -math.sin(thh)],
                      [math.sin(thh),  math.cos(thh)]])
        t = np.array([qx, qy])
        S = np.stack([bsx * (px - ax), py - ay])
        for _ in range(iters):
            P = R @ S + t[:, None]
            bi, bd = nearest(P[0], P[1])
            good = (bi >= 0) & (bd < cell ** 2)
            if int(good.sum()) < 6:
                break
            Sg = S[:, good]
            Qg = np.stack([hx[bi[good]], hy[bi[good]]])
            scn = Sg.mean(1, keepdims=True)
            qc = Qg.mean(1, keepdims=True)
            H = (Sg - scn) @ (Qg - qc).T
            U, _, Vt = np.linalg.svd(H)
            Rn = Vt.T @ U.T
            if np.linalg.det(Rn) < 0:
                Vt[-1] *= -1
                Rn = Vt.T @ U.T
            R = Rn
            t = qc[:, 0] - R @ scn[:, 0]
        # 品質統計：該面板擬合率 + 錨點殘差
        P = R @ S + t[:, None]
        bi, bd = nearest(P[0], P[1])
        fit = float(((bi >= 0) & (bd < cell ** 2)).mean())
        pa = R @ np.array([0.0, 0.0]) + t     # 錨點轉換後位置
        ares = float(np.hypot(pa[0] - qx, pa[1] - qy))

        def f(x, y):
            s2 = np.stack([bsx * (np.asarray(x, float) - ax),
                           np.asarray(y, float) - ay])
            p = R @ s2 + t[:, None] if s2.ndim > 1 else R @ s2 + t
            return (p[0], p[1])
        return f, fit, ares

    blocks = _cluster_blocks(mx, my)
    maps, cents, diag = [], [], []
    for bi_, b in enumerate(blocks):
        anc = None
        for a in anchors:
            if (b["xlo"] - 0.3 <= a[0] <= b["xhi"] + 0.3
                    and b["ylo"] - 0.3 <= a[1] <= b["yhi"] + 0.3):
                anc = a
                break
        if anc is not None:
            f, fit, ares = block_map(b, anc)
            maps.append(f)
            diag.append(f"面板{bi_ + 1}：擬合 {fit * 100:.1f}%、"
                        f"錨點誤差 {ares:.3f}mm")
        else:
            maps.append(g["T"])
            diag.append(f"面板{bi_ + 1}：⚠ 無錨點，使用整體自動配準")
        cents.append((b["cx"], b["cy"]))
    cents = np.array(cents, float)

    def T(x, y):
        xa = np.asarray(x, float)
        ya = np.asarray(y, float)
        if xa.ndim == 0:
            k = int(np.argmin((cents[:, 0] - float(xa)) ** 2
                              + (cents[:, 1] - float(ya)) ** 2))
            return maps[k](float(xa), float(ya))
        ox = np.empty_like(xa)
        oy = np.empty_like(ya)
        d = ((xa[:, None] - cents[None, :, 0]) ** 2
             + (ya[:, None] - cents[None, :, 1]) ** 2)
        kk = np.argmin(d, axis=1)
        for j in range(len(maps)):
            m = kk == j
            if m.any():
                cxx, cyy = maps[j](xa[m], ya[m])
                ox[m] = cxx
                oy[m] = cyy
        return (ox, oy)
    T.diag = diag      # 各面板品質資訊（供確認對話框顯示）
    return T


def parse_nc_file(path):
    """解析 LCH 加工 .nc：依 Operation 1~4 區段抽取數值 G 碼路徑
    （G00/G01 直線、G02/G03 圓弧含整圓），StartJob→AbortJob 之間視為加工。
    回傳 [ {op, cut, pts:[(x,y),...]}, ... ]；微孔（DrillDataSet 振鏡批次）不在其中。"""
    txt = open(path, encoding="utf-8", errors="replace").read()
    op = 0
    cutting = False
    cur = None
    segs = []
    seen = {}          # NC 內實際編號 → 依出現順序的 1,2,3,…
    num = r"(-?\d+\.?\d*)"
    re_op = re.compile(r"Operation\s+(\d+)\s*-")
    re_xy = re.compile(r"\bG0?([0123])\b[^X]*X" + num + r"\s*Y" + num)
    re_ij = re.compile(r"I" + num + r"\s*J" + num)
    for ln in txt.splitlines():
        m = re_op.search(ln)
        if m:
            actual = int(m.group(1))
            if actual not in seen:
                seen[actual] = len(seen) + 1
            op = seen[actual]
            continue
        if "StartJob" in ln:
            cutting = True
        if "AbortJob" in ln:
            cutting = False
        m = re_xy.search(ln)
        if not m:
            continue
        g = int(m.group(1))
        x, y = float(m.group(2)), float(m.group(3))
        if g in (2, 3):
            mij = re_ij.search(ln)
            if mij and cur is not None:
                i, j = float(mij.group(1)), float(mij.group(2))
                cx, cy = cur[0] + i, cur[1] + j
                r = math.hypot(i, j)
                a0 = math.atan2(cur[1] - cy, cur[0] - cx)
                a1 = math.atan2(y - cy, x - cx)
                if abs(cur[0] - x) < 1e-9 and abs(cur[1] - y) < 1e-9:
                    sweep = 2 * math.pi          # 整圓
                else:
                    sweep = (a1 - a0) % (2 * math.pi)
                if g == 2 and sweep > 0:
                    sweep -= 2 * math.pi          # G02 順時針
                n = max(12, int(abs(sweep) / (2 * math.pi) * 48))
                pts = [(cx + r * math.cos(a0 + sweep * k / n),
                        cy + r * math.sin(a0 + sweep * k / n))
                       for k in range(n + 1)]
                segs.append(dict(op=op, cut=cutting, pts=pts))
                cur = (x, y)
                continue
        if cur is not None:
            segs.append(dict(op=op, cut=cutting and g != 0, pts=[cur, (x, y)]))
        cur = (x, y)
    return segs


NC_OP_COLORS = {1: "#2ecc71", 2: "#3498db", 3: "#ff8c42", 4: "#b678f0"}
NC_MOVE_COLOR = "#8a8f98"


def parse_dxf_file(path):
    """解析 DXF：把 LINE/LWPOLYLINE/POLYLINE/CIRCLE/ARC/ELLIPSE/SPLINE 等
    圖元統一攤平成折線，INSERT（圖塊）遞迴展開，POINT 另收集。
    回傳 {"polys": [[(x,y),...],...], "points": [(x,y),...]}。需要 ezdxf 套件。"""
    import ezdxf                      # noqa: PLC0415（缺套件時由呼叫端提示）
    from ezdxf import path as ezpath  # noqa: PLC0415
    doc = ezdxf.readfile(path)
    msp = doc.modelspace()
    polys, points = [], []

    def handle(e, depth=0):
        if depth > 4:
            return
        t = e.dxftype()
        if t == "INSERT":
            try:
                for v in e.virtual_entities():
                    handle(v, depth + 1)
            except Exception:  # noqa: BLE001
                pass
            return
        if t == "POINT":
            loc = e.dxf.location
            points.append((float(loc.x), float(loc.y)))
            return
        try:
            p = ezpath.make_path(e)
            pts = [(float(v.x), float(v.y)) for v in p.flattening(0.05)]
            if len(pts) >= 2:
                polys.append(pts)
        except Exception:  # noqa: BLE001
            pass

    for e in msp:
        handle(e)
    return {"polys": polys, "points": points}


def parse_cal_file(path):
    """解析 Aerotech A3200 2D 校正檔（.CAL）。
    結構：註解(')＋兩行 :START2D 表頭＋每列「ncols×3 個值 ;Row #n」＋:END。
    回傳 {"grid": (nrows,ncols,3) ndarray（單位依 CORUNIT，通常 µm）,
          "sdr","sdc","offr","offc","header": 原始表頭行清單}"""
    with open(path, "rb") as _fh:
        rawb = _fh.read()
    crlf = b"\r\n" in rawb            # 換行樣式需從二進位判斷（文字模式會被轉掉）
    raw = rawb.decode("ascii", errors="replace")
    lines = raw.splitlines()
    header, data, data_idx = [], [], []
    sdr = sdc = 1.0
    offr = offc = 0.0
    ncols = None
    in_d = False
    for li, ln in enumerate(lines):
        s = ln.split(";")[0].strip()      # 去掉 ;Row #n 類註解
        if s.startswith(":START2D"):
            header.append(ln)
            toks = s.split()
            if "=" not in s and len(toks) >= 8:
                sdr = float(toks[5])
                sdc = float(toks[6])
                ncols = int(float(toks[7]))
            else:
                for t in toks[1:]:
                    if t.startswith("OFFSETROW="):
                        offr = float(t.split("=")[1])
                    elif t.startswith("OFFSETCOL="):
                        offc = float(t.split("=")[1])
            in_d = True
            continue
        if s.startswith(":END"):
            break
        if not s or s.startswith("'"):
            if not in_d:
                header.append(ln)
            continue
        if in_d:
            data.append([float(t) for t in s.split()])
            data_idx.append(li)
    if not data:
        raise ValueError("找不到補償數值資料（:START2D 之後沒有數字列）")
    import numpy as _np
    arr = _np.array(data, float)
    if ncols is None or arr.shape[1] != ncols * 3:
        ncols = arr.shape[1] // 3
    grid = arr.reshape(arr.shape[0], ncols, 3)
    return {"grid": grid, "sdr": sdr, "sdc": sdc,
            "offr": offr, "offc": offc, "header": header,
            "lines": lines, "data_idx": data_idx, "crlf": crlf}


def nc_operation_order(path):
    """回傳 .nc 內 Operation 區段的實際編號（依出現順序，例如 [74,75,76,77]）。"""
    txt = open(path, encoding="utf-8", errors="replace").read()
    order = []
    for m in re.finditer(r"Operation\s+(\d+)\s*-", txt):
        a = int(m.group(1))
        if a not in order:
            order.append(a)
    return order


def parse_nc_loops(path):
    """統計 .nc 各 Operation 的 CutRepeat 迴圈處數：{順序編號: 迴圈站點數}。
    Operation 依出現順序重新編號為 1,2,3,…（與 parse_nc_file 一致）。"""
    txt = open(path, encoding="utf-8", errors="replace").read()
    seen = {}
    out = {}
    re_op = re.compile(r"Operation\s+(\d+)\s*-")
    re_loop = re.compile(r"while\s*\(\s*Count\s*<\s*Operation\[(\d+)\]"
                         r"\.CutRepeat\s*\)")
    for ln in txt.splitlines():
        m = re_op.search(ln)
        if m:
            a = int(m.group(1))
            if a not in seen:
                seen[a] = len(seen) + 1
            continue
        m = re_loop.search(ln)
        if m:
            a = int(m.group(1))
            if a not in seen:
                seen[a] = len(seen) + 1
            o = seen[a]
            out[o] = out.get(o, 0) + 1
    return out


def find_nc_cutrepeat(nc_path, order=None):
    """在 .nc 同層（或 ProgramObjects）找 Operation.csv，讀出各 Operation 的
    CutRepeat 實際次數：{順序編號: 次數}；找不到回傳 None。
    order＝.nc 內實際編號清單（例如 [74,75,76,77]），用它對到 CSV 的列。"""
    d = os.path.dirname(os.path.abspath(nc_path))
    cands = [os.path.join(d, "Operation.csv"),
             os.path.join(d, "ProgramObjects", "Operation.csv"),
             os.path.join(os.path.dirname(d), "ProgramObjects",
                          "Operation.csv")]
    if not order:
        order = [1, 2, 3, 4]
    for c in cands:
        if not os.path.isfile(c):
            continue
        try:
            df = read_csv(c)
        except Exception:  # noqa: BLE001
            continue
        col = next((cc for cc in df.columns
                    if "cutrepeat" in str(cc).lower()), None)
        if col is None:
            continue
        vals = pd.to_numeric(df[col], errors="coerce")
        out = {}
        for seq, actual in enumerate(order, 1):
            if 0 <= actual < len(vals) and np.isfinite(vals.iloc[actual]):
                out[seq] = int(vals.iloc[actual])
        if out:
            return out
    return None


# ===================== 表格模型（虛擬化，支援上萬列） =====================
class DataFrameModel(QtCore.QAbstractTableModel):
    def __init__(self, df):
        super().__init__()
        self._df = df.reset_index(drop=True)
        self._hl = -1

    def rowCount(self, parent=None):
        return len(self._df)

    def columnCount(self, parent=None):
        return self._df.shape[1]

    def data(self, index, role=QtCore.Qt.DisplayRole):
        if not index.isValid():
            return None
        if role == QtCore.Qt.DisplayRole:
            v = self._df.iat[index.row(), index.column()]
            return "" if pd.isna(v) else str(v)
        if role == QtCore.Qt.TextAlignmentRole:
            return int(QtCore.Qt.AlignCenter)
        return None

    def headerData(self, sec, orient, role=QtCore.Qt.DisplayRole):
        if role == QtCore.Qt.DisplayRole and orient == QtCore.Qt.Horizontal:
            # 括號部分換到下一行顯示
            return str(self._df.columns[sec]).replace("(", "\n(")
        return None

    def set_highlight(self, row):
        old = self._hl
        self._hl = row
        for r in (old, row):
            if 0 <= r < self.rowCount():
                self.dataChanged.emit(self.index(r, 0),
                                      self.index(r, self.columnCount() - 1))


def with_index(df):
    """在最前面加一欄「該區域加工順序」(從 0 起)。"""
    d = df.copy()
    d.insert(0, "該區域加工順序", range(len(df)))
    return d


def make_table(df, on_row):
    """QTableView（虛擬化）+ 單列選取回呼 on_row(idx)。"""
    view = QtWidgets.QTableView()
    view.setModel(DataFrameModel(df))
    view.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
    view.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
    view.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
    view.verticalHeader().setVisible(False)
    hh = view.horizontalHeader()
    hh.setStretchLastSection(True)
    hh.setDefaultAlignment(QtCore.Qt.AlignCenter)
    hh.setMinimumHeight(46)   # 容納兩行表頭（括號換行）
    view.setStyleSheet(
        "QTableView{selection-background-color:#bdbdbd;selection-color:black;}")
    view._suppress = False

    def _sel():
        if getattr(view, "_suppress", False):
            return
        idxs = view.selectionModel().selectedRows()
        if idxs:
            on_row(idxs[0].row())
    view.selectionModel().selectionChanged.connect(lambda *a: _sel())
    return view


def highlight_table_row(view, idx):
    m = view.model()
    if 0 <= idx < m.rowCount():
        view._suppress = True
        view.selectRow(idx)
        view.scrollTo(m.index(idx, 0),
                      QtWidgets.QAbstractItemView.PositionAtCenter)
        view._suppress = False


# ===================== 繪圖面板（pyqtgraph） =====================
class PlotPanel(QtWidgets.QWidget):
    lockChanged = QtCore.pyqtSignal(str, int)  # (series name, idx)

    def __init__(self, title="", label_prefix="#", show_reset=True, hint=None):
        super().__init__()
        self.label_prefix = label_prefix
        self.series = []
        self.red = None
        self.flip = False
        self.rot = 0.0
        self.lock = None         # (kind, name, idx)
        self.items = {}
        self.red_item = None
        self.base_half = 1.0

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        bar = QtWidgets.QHBoxLayout()
        if show_reset:
            b = QtWidgets.QPushButton("⟲ 重置")
            b.clicked.connect(self.reset)
            bar.addWidget(b)
        self.info = QtWidgets.QLabel(
            hint or "點圖上的點即鎖定並放大；滾輪以游標為中心縮放、可拖曳平移")
        bar.addWidget(self.info)
        bar.addStretch(1)
        lay.addLayout(bar)

        self.plot = pg.PlotWidget()
        self.plot.setAspectLocked(True)
        self.plot.showGrid(x=True, y=True, alpha=0.2)
        self.plot.setTitle(title)
        self.plot.setLabel("bottom", "X")
        self.plot.setLabel("left", "Y")
        lay.addWidget(self.plot)
        self.vb = self.plot.getViewBox()
        green = pg.mkPen((0, 160, 0), style=QtCore.Qt.DotLine)
        self.plot.addItem(pg.InfiniteLine(pos=0, angle=0, pen=green))
        self.plot.addItem(pg.InfiniteLine(pos=0, angle=90, pen=green))

        self.lock_ring = pg.ScatterPlotItem(
            symbol="o", size=26, brush=None, pen=pg.mkPen("r", width=2))
        self.lock_ring.setZValue(50)
        self.lock_text = pg.TextItem("", color="r", anchor=(0, 1))
        self.lock_text.setZValue(51)
        self.plot.addItem(self.lock_ring)
        self.plot.addItem(self.lock_text)

        self._gx = self._gy = None
        self._gmeta = []
        self._region = {}
        self._gvisible = None
        self._red_disp = None
        self.plot.scene().sigMouseClicked.connect(self._on_scene_click)

    # ---- 資料 ----
    def set_series(self, series):
        self.series = series
        self.lock = None

    def set_red(self, rx, ry, ids=None):
        if rx is not None and len(rx):
            self.red = {"rx": np.asarray(rx, float), "ry": np.asarray(ry, float),
                        "ids": ids}
        else:
            self.red = None

    def set_flip_rot(self, flip, rot):
        self.flip = bool(flip)
        self.rot = float(rot)
        self.draw()

    def draw(self):
        for it in self.items.values():
            self.plot.removeItem(it)
        self.items = {}
        if self.red_item is not None:
            self.plot.removeItem(self.red_item)
            self.red_item = None
        allv = [0.0]
        gx, gy, meta = [], [], []
        self._region = {}
        cum = 0
        for s in self.series:
            tx, ty = _xform(s["rx"], s["ry"], self.flip, self.rot)
            tx = np.asarray(tx, float)
            ty = np.asarray(ty, float)
            it = pg.ScatterPlotItem(x=tx, y=ty, pen=None, size=6,
                                    brush=pg.mkBrush(s["color"]))
            it.setVisible(s.get("visible", True))
            self.plot.addItem(it)
            self.items[s["name"]] = it
            n = len(tx)
            gx.append(tx)
            gy.append(ty)
            meta.extend([(s["name"], k) for k in range(n)])
            self._region[s["name"]] = (cum, cum + n)
            cum += n
            msk = ~(np.isnan(tx) | np.isnan(ty))
            if s.get("visible", True) and msk.any():
                allv += [float(np.max(np.abs(tx[msk]))),
                         float(np.max(np.abs(ty[msk])))]
        if gx:
            self._gx = np.concatenate(gx)
            self._gy = np.concatenate(gy)
            self._gmeta = meta
            self._gvisible = np.ones(len(self._gx), bool)
            for s in self.series:
                if not s.get("visible", True):
                    a, b = self._region[s["name"]]
                    self._gvisible[a:b] = False
        else:
            self._gx = self._gy = None
            self._gmeta = []
            self._gvisible = None
        self._red_disp = None
        if self.red is not None:
            rtx, rty = _xform(self.red["rx"], self.red["ry"], self.flip, self.rot)
            self._red_disp = (np.asarray(rtx, float), np.asarray(rty, float))
            self.red_item = pg.ScatterPlotItem(
                x=rtx, y=rty, symbol="x", size=12, brush=pg.mkBrush("r"),
                pen=pg.mkPen("r"))
            self.red_item.setZValue(10)
            self.plot.addItem(self.red_item)
            allv += [float(np.nanmax(np.abs(rtx))), float(np.nanmax(np.abs(rty)))]
        m = max(abs(min(allv)), abs(max(allv))) or 1.0
        self.base_half = m * 1.05
        self._update_lock()
        self.reset_view()

    def reset_view(self):
        h = self.base_half
        self.vb.setRange(xRange=(-h, h), yRange=(-h, h), padding=0)

    def set_series_visible(self, name, vis):
        if name in self.items:
            self.items[name].setVisible(vis)
        if self._gvisible is not None and name in self._region:
            a, b = self._region[name]
            self._gvisible[a:b] = vis

    # ---- 鎖定：場景點擊 + numpy 找最近可見點（不靠 sigClicked，較穩） ----
    def _on_scene_click(self, ev):
        try:
            if ev.button() != QtCore.Qt.LeftButton:
                return
        except Exception:  # noqa: BLE001
            return
        pt = self.vb.mapSceneToView(ev.scenePos())
        x, y = pt.x(), pt.y()
        best = None
        if self._gx is not None and len(self._gx):
            d2 = (self._gx - x) ** 2 + (self._gy - y) ** 2
            # 排除不可見與座標為 NaN 的點（NaN 會讓 argmin 誤判成最小值）
            d2 = np.where(self._gvisible & np.isfinite(d2), d2, np.inf)
            gi = int(np.argmin(d2))
            if np.isfinite(d2[gi]):
                best = (float(d2[gi]), "series", self._gmeta[gi])
        if self._red_disp is not None and len(self._red_disp[0]):
            rx, ry = self._red_disp
            d2 = (rx - x) ** 2 + (ry - y) ** 2
            d2 = np.where(np.isfinite(d2), d2, np.inf)
            ri = int(np.argmin(d2))
            if np.isfinite(d2[ri]) and (best is None or d2[ri] < best[0]):
                best = (float(d2[ri]), "red", ri)
        if best is None:
            return
        (vx0, vx1), _vy = self.vb.viewRange()
        tol = (vx1 - vx0) * 0.04
        if best[0] > tol * tol:
            return
        if best[1] == "series":
            name, local = best[2]
            self.lock = ("series", name, local)
            self._update_lock()
            self._zoom_lock()
            self.lockChanged.emit(name, local)
        else:
            self.lock = ("red", None, best[2])
            self._update_lock()
            self._zoom_lock()

    def lock_series_point(self, name, idx):
        self.lock = ("series", name, idx)
        self._update_lock()
        self._zoom_lock()

    def _locked_raw(self):
        if self.lock is None:
            return None
        kind, name, idx = self.lock
        if kind == "series":
            s = next((s for s in self.series if s["name"] == name), None)
            if s is not None and 0 <= idx < len(s["rx"]):
                return s["rx"][idx], s["ry"][idx], s
        elif kind == "red" and self.red is not None and 0 <= idx < len(self.red["rx"]):
            return self.red["rx"][idx], self.red["ry"][idx], None
        return None

    def _lock_label(self):
        if self.lock is None:
            return ""
        kind, name, idx = self.lock
        if kind == "series":
            s = next((s for s in self.series if s["name"] == name), None)
            if s is not None and s.get("ids") is not None:
                return f"{self.label_prefix}{s['ids'][idx]}"
            return f"{self.label_prefix}{idx}"
        if kind == "red":
            ids = self.red.get("ids") if self.red else None
            return f"矩形 {ids[idx]}" if ids is not None else "超規點"
        return ""

    def _update_lock(self):
        lr = self._locked_raw()
        if lr is None:
            self.lock_ring.setData([], [])
            self.lock_text.setText("")
            return
        lx, ly = _xform(lr[0], lr[1], self.flip, self.rot)
        self.lock_ring.setData([lx], [ly])
        self.lock_text.setText(self._lock_label())
        self.lock_text.setPos(lx, ly)

    def _zoom_lock(self):
        lr = self._locked_raw()
        if lr is None:
            return
        lx, ly = _xform(lr[0], lr[1], self.flip, self.rot)
        if not (np.isfinite(lx) and np.isfinite(ly)):
            return          # 座標為 NaN（無中心座標的矩形）不放大，避免視圖壞掉
        h = self.base_half / FOCUS_ZOOM
        self.vb.setRange(xRange=(lx - h, lx + h), yRange=(ly - h, ly + h),
                         padding=0)

    def reset(self):
        self.lock = None
        self._update_lock()
        self.reset_view()


# ===================== 可折疊檔案列（合併頁右側） =====================
class FileRow(QtWidgets.QWidget):
    def __init__(self, name, df, color, on_row, on_toggle):
        super().__init__()
        self.name, self.df, self.on_row = name, df, on_row
        self.view = None
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        head = QtWidgets.QHBoxLayout()
        sw = QtWidgets.QLabel()
        sw.setFixedSize(14, 14)
        sw.setStyleSheet(f"background:{color};border:1px solid #888;")
        head.addWidget(sw)
        self.chk = QtWidgets.QCheckBox()
        self.chk.setChecked(True)
        self.chk.toggled.connect(lambda v: on_toggle(name, v))
        head.addWidget(self.chk)
        self.btn = QtWidgets.QToolButton()
        self.btn.setText(f"▶ {name}（{len(df)} 列）")
        self.btn.setStyleSheet("text-align:left;")
        self.btn.setCheckable(True)
        self.btn.clicked.connect(self._toggle)
        head.addWidget(self.btn, 1)
        lay.addLayout(head)
        self.holder = QtWidgets.QVBoxLayout()
        lay.addLayout(self.holder)

    def _toggle(self):
        if self.btn.isChecked():
            if self.view is None:
                self.view = make_table(with_index(self.df), self.on_row)
                self.view.setMinimumHeight(320)
                # 三欄等寬、填滿、且不讓使用者調整欄寬
                self.view.horizontalHeader().setSectionResizeMode(
                    QtWidgets.QHeaderView.Stretch)
                self.holder.addWidget(self.view)
            self.view.setVisible(True)
            self.btn.setText(f"▼ {self.name}（{len(self.df)} 列）")
        else:
            if self.view is not None:
                self.view.setVisible(False)
            self.btn.setText(f"▶ {self.name}（{len(self.df)} 列）")

    def expand(self):
        if not self.btn.isChecked():
            self.btn.setChecked(True)
            self._toggle()

    def collapse(self):
        if self.btn.isChecked():
            self.btn.setChecked(False)
            self._toggle()

    def highlight(self, idx):
        self.expand()
        highlight_table_row(self.view, idx)

    def set_check(self, v):
        self.chk.setChecked(v)


# ===================== 座標檢視器分頁 =====================
class CoordTab(QtWidgets.QWidget):
    def __init__(self, datasets, combined, app, red=None, title=None):
        super().__init__()
        self.datasets = datasets
        self.combined = combined
        self.app = app
        self.red = red
        self._title = title
        self.visible = {d[0]: True for d in datasets}
        self.files = {}
        self.scroll = None
        self._anim = None
        self._anim_active = False

        split = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(split)

        left = QtWidgets.QWidget()
        lv = QtWidgets.QVBoxLayout(left)
        ctrl = QtWidgets.QHBoxLayout()
        if combined:
            ba = QtWidgets.QPushButton("✅ 全部顯示")
            ba.clicked.connect(lambda: self.set_all(True))
            ctrl.addWidget(ba)
            bh = QtWidgets.QPushButton("⬜ 全部隱藏")
            bh.clicked.connect(lambda: self.set_all(False))
            ctrl.addWidget(bh)
            if red is not None:
                # 疊合圖：把「重置」放在這個空位
                rb = QtWidgets.QPushButton("⟲ 重置")
                rb.clicked.connect(lambda: self.panel.reset())
                ctrl.addWidget(rb)
            elif getattr(app, "_drill_loaded", False):
                # 依序隱藏依 DrillDataSet 順序播放，載入 DrillDataSet 後才顯示
                self.anim_btn = QtWidgets.QPushButton("▶️ 依序隱藏")
                self.anim_btn.clicked.connect(self.toggle_anim)
                ctrl.addWidget(self.anim_btn)
        self.flip_chk = QtWidgets.QCheckBox("🔄 翻轉到背面")
        self.flip_chk.setChecked(app.flip)
        self.flip_chk.toggled.connect(self._fr)
        ctrl.addWidget(self.flip_chk)
        ctrl.addWidget(QtWidgets.QLabel("逆時針旋轉(度)"))
        self.rot_spin = QtWidgets.QDoubleSpinBox()
        self.rot_spin.setRange(-360, 360)
        self.rot_spin.setValue(app.rot)
        self.rot_spin.valueChanged.connect(self._fr)
        ctrl.addWidget(self.rot_spin)
        ctrl.addStretch(1)
        lv.addLayout(ctrl)

        if red is not None:
            # 疊合圖：不放內建重置（已移到上方工具列），並加第二行說明
            self.panel = PlotPanel(
                self._title or "全部 CSV（合併）", label_prefix="",
                show_reset=False,
                hint="點圖上的點即鎖定並放大；滾輪以游標為中心縮放、可拖曳平移\n"
                     "該疊合圖主要提供粗略觀測超規位置坐落於何微孔區")
        else:
            self.panel = PlotPanel(
                self._title or ("全部 CSV（合併）" if combined else datasets[0][0]),
                label_prefix="" if combined else "#")
        self.panel.lockChanged.connect(self._on_chart_lock)
        lv.addWidget(self.panel)
        split.addWidget(left)

        right = QtWidgets.QWidget()
        rv = QtWidgets.QVBoxLayout(right)
        if combined:
            rv.addWidget(QtWidgets.QLabel("各檔案（勾選=顯示，展開點列即鎖定）"))
            scroll = QtWidgets.QScrollArea()
            scroll.setWidgetResizable(True)
            inner = QtWidgets.QWidget()
            iv = QtWidgets.QVBoxLayout(inner)
            for name, df, xc, yc, color in datasets:
                fr = FileRow(name, df, color,
                             lambda i, n=name: self._on_table(n, i),
                             self.on_toggle)
                iv.addWidget(fr)
                self.files[name] = fr
            iv.addStretch(1)
            scroll.setWidget(inner)
            self.scroll = scroll
            rv.addWidget(scroll)
        else:
            name, df, xc, yc, color = datasets[0]
            self.single = make_table(with_index(df),
                                     lambda i: self._on_table(name, i))
            self.single.horizontalHeader().setSectionResizeMode(
                QtWidgets.QHeaderView.Stretch)
            rv.addWidget(self.single)
        split.addWidget(right)
        split.setSizes([800, 460])

        self.panel.set_series(self._series())
        if self.red is not None:
            self.panel.set_red(self.red["rx"], self.red["ry"],
                               self.red.get("ids"))
        self.panel.flip = app.flip
        self.panel.rot = app.rot
        self.panel.draw()

    def _series(self):
        out = []
        for name, df, xc, yc, color in self.datasets:
            if xc is None or yc is None:
                continue
            rx = pd.to_numeric(df[xc], errors="coerce").to_numpy(float)
            ry = pd.to_numeric(df[yc], errors="coerce").to_numpy(float)
            out.append({"name": name, "rx": rx, "ry": ry, "color": color,
                        "ids": None, "visible": self.visible.get(name, True)})
        return out

    def _fr(self):
        self.app.flip = self.flip_chk.isChecked()
        self.app.rot = float(self.rot_spin.value())
        for s in self.panel.series:
            s["visible"] = self.visible.get(s["name"], True)
        self.panel.set_flip_rot(self.app.flip, self.app.rot)

    def _on_chart_lock(self, name, idx):
        if self.combined:
            self.app._last_hole = (name, idx)   # 記錄供設面板錨點
            self.app.sync_to_meas(name, idx)    # 反向鎖定量測分頁（雙向）
            target = None
            for n, fr in self.files.items():
                if n == name:
                    fr.highlight(idx)      # 展開 + 灰底標示對應列
                    target = fr
                else:
                    fr.collapse()          # 其他收合
            # 展開後把該檔案列捲進可視範圍（等版面更新完再捲）
            if target is not None and self.scroll is not None:
                QtCore.QTimer.singleShot(
                    0, lambda t=target: self._scroll_to_file(t))
        else:
            highlight_table_row(self.single, idx)

    def _scroll_to_file(self, fr):
        if self.scroll is None:
            return
        top = fr.mapTo(self.scroll.widget(), QtCore.QPoint(0, 0)).y()
        self.scroll.verticalScrollBar().setValue(max(0, top - 4))

    def lock_hole(self, name, idx):
        """外部（量測矩形對應）鎖定某區域第 idx 個孔：紅圈放大 + 展開該檔案列。"""
        self.panel.lock_series_point(name, idx)
        target = None
        for n, fr in self.files.items():
            if n == name:
                fr.highlight(idx)
                target = fr
            else:
                fr.collapse()
        if target is not None and self.scroll is not None:
            QtCore.QTimer.singleShot(0, lambda t=target: self._scroll_to_file(t))

    def _on_table(self, name, idx):
        self.panel.lock_series_point(name, idx)

    def on_toggle(self, name, vis):
        self.visible[name] = vis
        self.panel.set_series_visible(name, vis)

    def set_all(self, vis):
        for name in self.visible:
            self.visible[name] = vis
            if name in self.files:
                self.files[name].set_check(vis)
            self.panel.set_series_visible(name, vis)

    def toggle_anim(self):
        if self._anim_active:
            # 再按一次：停止並復原全部顯示
            if self._anim is not None:
                self._anim.stop()
                self._anim = None
            self.set_all(True)
            self._anim_active = False
            self.anim_btn.setText("▶️ 依序隱藏")
        else:
            self._anim_active = True
            self.anim_btn.setText("⏹ 停止依序隱藏並復原")
            self.set_all(True)
            self._seq = [d[0] for d in self.datasets]
            self._ai = 0
            self._anim = QtCore.QTimer(self)
            self._anim.timeout.connect(self._step)
            self._anim.start(HIDE_INTERVAL_MS)

    def _step(self):
        if self._ai >= len(self._seq):
            if self._anim is not None:
                self._anim.stop()
            self._anim = None
            return  # 播完保持「停止並復原」狀態，再按一次即復原
        name = self._seq[self._ai]
        self.visible[name] = False
        if name in self.files:
            self.files[name].set_check(False)
        self.panel.set_series_visible(name, False)
        self._ai += 1


# ===================== 量測檔分析分頁 =====================
class DistPanel(QtWidgets.QWidget):
    """各項分佈圖：把勾選的欄位各自用不同顏色畫在同一張圖。
    X=矩形順序（第幾個）、Y=該欄數值。滾輪縮放、拖曳平移，放大後刻度自動變細。
    點圖上的點（或點右側列表）會鎖定該矩形：紅圈標示、放大置中，並同步列表。"""

    lockChanged = QtCore.pyqtSignal(int)   # 送出被鎖定矩形的「列位置」

    def __init__(self):
        super().__init__()
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        bar = QtWidgets.QHBoxLayout()
        rb = QtWidgets.QPushButton("⟲ 重置")
        rb.clicked.connect(self.reset)
        bar.addWidget(rb)
        self.info = QtWidgets.QLabel(
            "勾選右側資料表表頭上方的欄位，再按「產生各項分佈圖」。")
        bar.addWidget(self.info)
        bar.addStretch(1)
        lay.addLayout(bar)
        self.plot = pg.PlotWidget()
        self.plot.showGrid(x=True, y=True, alpha=0.2)
        self.plot.setTitle("各項分佈圖")
        self.plot.setLabel("bottom", "矩形順序（第幾個）")
        self.plot.setLabel("left", "數值")
        self.legend = self.plot.addLegend(offset=(10, 10))
        lay.addWidget(self.plot)
        self.vb = self.plot.getViewBox()
        self._items = []
        self._gx = self._gy = self._gpos = None
        self._xr = (0.0, 1.0)
        self._yr = (0.0, 1.0)
        self.lock_ring = pg.ScatterPlotItem(
            symbol="o", size=26, brush=None, pen=pg.mkPen("r", width=2))
        self.lock_ring.setZValue(50)
        self.plot.addItem(self.lock_ring)
        self.plot.scene().sigMouseClicked.connect(self._on_click)

    def set_series(self, series):
        """series: list of (name, y(np.array), color_hex)。"""
        for it in self._items:
            self.plot.removeItem(it)   # 一併從 legend 移除
        self._items = []
        self.lock_ring.setData([], [])
        if not series:
            self.info.setText("沒有勾選任何欄位，請勾選後再按「產生各項分佈圖」。")
            self._gx = self._gy = self._gpos = None
            return
        gx, gy, gp = [], [], []
        for name, y, color in series:
            y = np.asarray(y, float)
            x = np.arange(len(y), dtype=float)
            m = ~np.isnan(y)
            it = self.plot.plot(x[m], y[m], pen=None, symbol="o",
                                symbolSize=6, symbolPen=None,
                                symbolBrush=pg.mkBrush(color), name=name)
            self._items.append(it)
            gx.append(x[m])
            gy.append(y[m])
            gp.append(x[m])
        self._gx = np.concatenate(gx) if gx else None
        self._gy = np.concatenate(gy) if gy else None
        self._gpos = (np.concatenate(gp).astype(int)
                      if gp else None)
        self.info.setText(f"已畫出 {len(series)} 個欄位（不同顏色）；"
                          "點圖上的點或右側列表即可鎖定、紅圈標示並放大。")
        self.plot.autoRange()
        (vx0, vx1), (vy0, vy1) = self.vb.viewRange()
        self._xr = (vx0, vx1)
        self._yr = (vy0, vy1)

    def _on_click(self, ev):
        try:
            if ev.button() != QtCore.Qt.LeftButton:
                return
        except Exception:  # noqa: BLE001
            return
        if self._gx is None or not len(self._gx):
            return
        pt = self.vb.mapSceneToView(ev.scenePos())
        x, y = pt.x(), pt.y()
        (vx0, vx1), (vy0, vy1) = self.vb.viewRange()
        sx = (vx1 - vx0) or 1.0
        sy = (vy1 - vy0) or 1.0
        d2 = ((self._gx - x) / sx) ** 2 + ((self._gy - y) / sy) ** 2
        gi = int(np.argmin(d2))
        if d2[gi] > 0.05 ** 2:      # 距離太遠不鎖
            return
        self._lock_xy(float(self._gx[gi]), float(self._gy[gi]))
        self.lockChanged.emit(int(self._gpos[gi]))

    def lock_pos(self, pos):
        """外部（點列表）指定鎖定某列位置：圈出該矩形的點並放大。"""
        if self._gpos is None:
            return
        idxs = np.where(self._gpos == int(pos))[0]
        if not len(idxs):
            return
        gi = int(idxs[0])
        self._lock_xy(float(self._gx[gi]), float(self._gy[gi]))

    def _lock_xy(self, lx, ly):
        self.lock_ring.setData([lx], [ly])
        xspan = (self._xr[1] - self._xr[0]) / FOCUS_ZOOM
        yspan = (self._yr[1] - self._yr[0]) / FOCUS_ZOOM
        self.vb.setRange(xRange=(lx - xspan / 2, lx + xspan / 2),
                         yRange=(ly - yspan / 2, ly + yspan / 2), padding=0)

    def reset(self):
        self.lock_ring.setData([], [])
        if self._gx is not None:
            self.vb.setRange(xRange=self._xr, yRange=self._yr, padding=0)


class HeaderCheckBar(QtWidgets.QWidget):
    """浮在 QTableView 表頭正上方、與各欄對齊的一排勾選框，用來選要畫的欄位。
    label_col 那一欄不放勾選框，改放一段（可換行、置中）說明文字。"""

    def __init__(self, view, ncols, label_col=0, label_text="", parent=None):
        super().__init__(parent)
        self.view = view
        self.header = view.horizontalHeader()
        self.ncols = ncols
        self.label_col = label_col
        self.boxes = {}          # col -> QCheckBox
        self.label = None
        for i in range(ncols):
            if i == label_col:
                self.label = QtWidgets.QLabel(label_text, self)
                self.label.setAlignment(QtCore.Qt.AlignCenter)
                self.label.setStyleSheet("color:#c8ccd0;")
            else:
                # 用「可勾選的小按鈕」當勾選框，完全不依賴主題的 checkbox 圖片，
                # 所以不會被裁成「[」。未勾=深色空框、勾=藍底。
                cb = QtWidgets.QPushButton(self)
                cb.setCheckable(True)
                cb.setCursor(QtCore.Qt.PointingHandCursor)
                cb.setToolTip("勾選以納入「各項分佈圖」（可複選）")
                cb.setStyleSheet(
                    "QPushButton{padding:0;margin:0;border:2px solid #9098a2;"
                    "border-radius:3px;background:#20242a;}"
                    "QPushButton:hover{border:2px solid #c8ccd0;}"
                    "QPushButton:checked{background:#3d6ea5;"
                    "border:2px solid #6aa9e0;}")
                self.boxes[i] = cb
        self.setFixedHeight(40)
        self.header.sectionResized.connect(self._reposition)
        self.header.sectionMoved.connect(self._reposition)
        self.header.geometriesChanged.connect(self._reposition)
        view.horizontalScrollBar().valueChanged.connect(self._reposition)
        QtCore.QTimer.singleShot(0, self._reposition)

    def _reposition(self, *a):
        W = self.width()
        H = self.height()
        for i in range(self.ncols):
            x = self.header.sectionViewportPosition(i)
            w = self.header.sectionSize(i)
            vis = w > 0 and (x + w) > 0 and x < W
            if i == self.label_col and self.label is not None:
                self.label.setGeometry(x, 0, max(w, 1), H)
                self.label.setVisible(vis)
            elif i in self.boxes:
                cb = self.boxes[i]
                cx = int(x + w / 2 - 10)
                cb.setVisible(vis)
                if vis:
                    cb.setGeometry(cx, H // 2 - 10, 20, 20)

    def resizeEvent(self, e):
        self._reposition()
        super().resizeEvent(e)

    def checked(self):
        return [i for i, cb in self.boxes.items() if cb.isChecked()]


class MeasTab(QtWidgets.QWidget):
    def __init__(self, mdf, app, fname=""):
        super().__init__()
        self.mdf = mdf
        self.app = app
        self.fname = fname
        self.ids = mdf["矩形編號"].tolist()
        self.xv = pd.to_numeric(mdf["X中心座標(量測值)"], errors="coerce").to_numpy(float)
        self.yv = pd.to_numeric(mdf["Y中心座標(量測值)"], errors="coerce").to_numpy(float)
        self.over = np.zeros(len(mdf), bool)

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 6)
        lay.setSpacing(4)
        big_btn = (
            "QPushButton{background:#2a2e34;border:1px solid #4a90d9;"
            "border-radius:12px;padding:12px 18px;font-weight:bold;}"
            "QPushButton:hover{background:#343b44;}")

        # 左邊：子分頁（量測中心座標分佈圖 / 各項分佈圖），只切換左半邊；
        #       右邊：所有控制項 + 資料表 疊成一欄，不隨子分頁切換
        split = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        self.left_tabs = QtWidgets.QTabWidget()
        # 讓分頁標籤明顯像「可切換的分頁」
        self.left_tabs.setStyleSheet(
            "QTabWidget::pane{border:1px solid #454b54;top:-1px;}"
            "QTabBar::tab{background:#2a2e34;color:#c8ccd0;"
            "border:1px solid #454b54;border-bottom:none;"
            "border-top-left-radius:6px;border-top-right-radius:6px;"
            "padding:8px 18px;margin-right:4px;font-weight:bold;font-size:13px;}"
            "QTabBar::tab:selected{background:#3d6ea5;color:white;}"
            "QTabBar::tab:hover{background:#343b44;}")
        self.panel = PlotPanel("量測中心座標分布圖（量測值）", label_prefix="矩形 ")
        self.panel.lockChanged.connect(self._on_chart_lock)
        self.dist = DistPanel()
        self.dist.lockChanged.connect(self._on_dist_lock)
        self.left_tabs.addTab(self.panel, "📈 量測中心座標分佈圖")
        self.left_tabs.addTab(self.dist, "📊 各項分佈圖")
        self.left_tabs.setCurrentIndex(0)
        split.addWidget(self.left_tabs)

        right = QtWidgets.QWidget()
        rv = QtWidgets.QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(6)

        # 檔案資訊 + 旋轉
        top = QtWidgets.QHBoxLayout()
        lbl = QtWidgets.QLabel(f"<b>檔案：{fname}</b>　已解析 {len(mdf)} 個矩形")
        lbl.setTextFormat(QtCore.Qt.RichText)
        top.addWidget(lbl)
        top.addStretch(1)
        top.addWidget(QtWidgets.QLabel("逆時針旋轉(度)"))
        self.rot_spin = QtWidgets.QDoubleSpinBox()
        self.rot_spin.setRange(-360, 360)
        self.rot_spin.valueChanged.connect(self.apply)
        top.addWidget(self.rot_spin)
        rv.addLayout(top)

        # 超規標紅設定：X中心/Y中心 第一列；間距/高度 換到第二列且對齊 X中心
        _spec_lbl = QtWidgets.QLabel(
            "🔴 超規紅標（輸入單位：mm；欄位輸入 0＝不檢查）　"
            "X/Y中心超規判定：量測值−CAD值＞上限、量測值−CAD值＜下限；　"
            "間距/高度超規判定：量測值＞上限、量測值＜下限。　"
            "間距＝孔的X方向尺寸、高度＝孔的Y方向尺寸（見右側示意圖）")
        _spec_lbl.setWordWrap(True)
        rv.addWidget(_spec_lbl)
        sg = QtWidgets.QGridLayout()
        sg.setContentsMargins(0, 0, 0, 0)
        sg.setHorizontalSpacing(6)
        sg.setVerticalSpacing(4)
        self.bounds = {}
        items = [("X中心", "X中心座標(量測值-CAD值)", "diff", 0, 0),
                 ("Y中心", "Y中心座標(量測值-CAD值)", "diff", 0, 6),
                 ("間距", "間距(量測值)", "abs", 1, 0),
                 ("高度", "高度(量測值)", "abs", 1, 6)]

        def _fmt(v):
            s = f"{v:.4f}".rstrip("0").rstrip(".")
            return s if s and s != "-" else "0"

        def _defaults(lab, mode):
            """載入時的預設門檻：X/Y中心 ±0.0025；
            間距/高度 依各自 CAD值（取中位數）＋0.002／−0.0005。"""
            if mode == "diff":
                return "0.0025", "-0.0025"
            cadcol = "間距(CAD值)" if lab == "間距" else "高度(CAD值)"
            cad = float("nan")
            if cadcol in self.mdf.columns:
                cad = pd.to_numeric(self.mdf[cadcol],
                                    errors="coerce").median()
            if pd.isna(cad):
                return "0", "0"
            return _fmt(cad + 0.002), _fmt(cad - 0.0005)

        disp = {"間距": "間距(X)", "高度": "高度(Y)"}   # 標示孔的軸向尺寸
        for lab, col, mode, r, c in items:
            dup, dlo = _defaults(lab, mode)
            sg.addWidget(QtWidgets.QLabel(disp.get(lab, lab) + "："), r, c)
            sg.addWidget(QtWidgets.QLabel("上限"), r, c + 1)
            up = QtWidgets.QLineEdit(dup)
            up.setFixedWidth(70)
            up.setToolTip(f"{lab} 上限：超過則標紅")
            sg.addWidget(up, r, c + 2)
            sg.addWidget(QtWidgets.QLabel("下限"), r, c + 3)
            lo = QtWidgets.QLineEdit(dlo)
            lo.setFixedWidth(70)
            lo.setToolTip(f"{lab} 下限：低於則標紅")
            sg.addWidget(lo, r, c + 4)
            self.bounds[col] = (up, lo, mode)
        # 每列左項結束後放「；」再接右項
        sep0 = QtWidgets.QLabel("；")
        sep1 = QtWidgets.QLabel("；")
        sg.addWidget(sep0, 0, 5)
        sg.addWidget(sep1, 1, 5)
        ap = QtWidgets.QPushButton("套用標紅")
        ap.setStyleSheet(big_btn)
        ap.clicked.connect(self.apply)
        sg.addWidget(ap, 0, 11, 2, 1)      # 跨兩列，放在右側
        ex = QtWidgets.QPushButton("📊 數據整理")
        ex.setStyleSheet(big_btn)
        ex.setToolTip("依刀具尺寸（間距/高度 CAD 值）分案件，"
                      "輸出 X/Y 量測數據＋統計＋散佈圖的 Excel")
        ex.clicked.connect(self.export_summary)
        sg.addWidget(ex, 0, 12, 2, 1)
        sg.addWidget(self._hole_legend(), 0, 13, 2, 1)
        sg.setColumnStretch(14, 1)
        rv.addLayout(sg)

        # 兩個大圓角按鈕各佔一半：產生各項分佈圖（左） / 產生疊合圖（右）
        btn_row = QtWidgets.QHBoxLayout()
        bdist = QtWidgets.QPushButton("📊 產生各項分佈圖（勾選欄位）")
        bdist.setStyleSheet(big_btn)
        bdist.setMinimumHeight(52)
        bdist.clicked.connect(self._make_dist)
        btn_row.addWidget(bdist, 1)
        self.bov = QtWidgets.QPushButton("🟥 產生疊合圖（紅點疊到座標檢視器）")
        self.bov.setStyleSheet(big_btn)
        self.bov.setMinimumHeight(52)
        self.bov.clicked.connect(lambda: app.show_overlay(self))
        btn_row.addWidget(self.bov, 1)
        bdx = QtWidgets.QPushButton("🧭 超規疊到 DXF 方格")
        bdx.setStyleSheet(big_btn)
        bdx.setMinimumHeight(52)
        bdx.clicked.connect(lambda: app.overlay_meas_on_dxf(self))
        btn_row.addWidget(bdx, 1)
        rv.addLayout(btn_row)

        # 分面板錨點引導：每個面板各設一個錨點後，才能產生疊合圖
        self._panels = _cluster_blocks(self.xv, self.yv)
        self.n_panels = max(len(self._panels), 1)
        self.anchor_hint = QtWidgets.QLabel()
        self.anchor_hint.setWordWrap(True)
        self.anchor_hint.setStyleSheet(
            "background:#2a2e34;border:1px solid #4a90d9;border-radius:6px;"
            "padding:6px;")
        rv.addWidget(self.anchor_hint)
        self.refresh_anchor_state()

        # 資料表：表頭上方每欄一個勾選框；「矩形編號」那欄改放「資料表(點列即鎖定)」說明。
        # 欄位改為等寬填滿（不橫向捲動），確保每一欄的勾選框都看得到。
        self.table = make_table(mdf, self._on_table)
        hh = self.table.horizontalHeader()
        # 欄寬自動依內容調整（表頭文字不被切到）；不夠寬時橫向捲動，勾選框會跟著捲
        hh.setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
        # 「矩形編號」欄固定加寬，讓上方「資料表(點列即鎖定)」以正常字級塞得下
        hh.setSectionResizeMode(0, QtWidgets.QHeaderView.Fixed)
        hh.resizeSection(0, 104)
        # 點表頭 → 底部顯示該欄平均值
        hh.setSectionsClickable(True)
        hh.sectionClicked.connect(self._on_header_clicked)
        self.checkbar = HeaderCheckBar(
            self.table, len(mdf.columns), label_col=0,
            label_text="資料表\n(點列即鎖定)")
        rv.addWidget(self.checkbar)
        rv.addWidget(self.table, 1)
        self.info = QtWidgets.QLabel("")
        self.info.setWordWrap(True)
        rv.addWidget(self.info)

        split.addWidget(right)
        # 左右固定各半、隨視窗等比例縮放，且不讓使用者拖動分隔線
        split.setSizes([1000, 1000])
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 1)
        split.setChildrenCollapsible(False)
        _h = split.handle(1)
        if _h is not None:
            _h.setEnabled(False)
        lay.addWidget(split, 1)

        self.apply()

    def _hole_legend(self):
        """小示意圖：一個孔（方框），水平雙箭頭＝間距(X)、垂直雙箭頭＝高度(Y)。"""
        pm = QtGui.QPixmap(170, 86)
        pm.fill(QtCore.Qt.transparent)
        qp = QtGui.QPainter(pm)
        qp.setRenderHint(QtGui.QPainter.Antialiasing)
        hole = QtCore.QRectF(30, 12, 58, 50)
        qp.setPen(QtGui.QPen(QtGui.QColor("#6ab7ff"), 2))
        qp.setBrush(QtGui.QColor(53, 184, 255, 36))
        qp.drawRect(hole)

        def arrow(x1, y1, x2, y2, color):
            qp.setPen(QtGui.QPen(QtGui.QColor(color), 2))
            qp.drawLine(QtCore.QPointF(x1, y1), QtCore.QPointF(x2, y2))
            a = 4.0
            if y1 == y2:      # 水平：兩端箭頭
                qp.drawLine(QtCore.QPointF(x1, y1),
                            QtCore.QPointF(x1 + a, y1 - a))
                qp.drawLine(QtCore.QPointF(x1, y1),
                            QtCore.QPointF(x1 + a, y1 + a))
                qp.drawLine(QtCore.QPointF(x2, y2),
                            QtCore.QPointF(x2 - a, y2 - a))
                qp.drawLine(QtCore.QPointF(x2, y2),
                            QtCore.QPointF(x2 - a, y2 + a))
            else:             # 垂直
                qp.drawLine(QtCore.QPointF(x1, y1),
                            QtCore.QPointF(x1 - a, y1 + a))
                qp.drawLine(QtCore.QPointF(x1, y1),
                            QtCore.QPointF(x1 + a, y1 + a))
                qp.drawLine(QtCore.QPointF(x2, y2),
                            QtCore.QPointF(x2 - a, y2 - a))
                qp.drawLine(QtCore.QPointF(x2, y2),
                            QtCore.QPointF(x2 + a, y2 - a))
        f = qp.font()
        f.setPointSize(8)
        qp.setFont(f)
        # 間距 = 孔的 X 方向尺寸（孔內水平雙箭頭 + 下方文字）
        yc = hole.center().y()
        arrow(hole.left() + 3, yc, hole.right() - 3, yc, "#ffd43b")
        qp.setPen(QtGui.QColor("#ffd43b"))
        qp.drawText(QtCore.QRectF(0, 64, 118, 20),
                    QtCore.Qt.AlignHCenter, "間距＝X")
        # 高度 = 孔的 Y 方向尺寸（右側垂直雙箭頭 + 文字）
        xr = hole.right() + 12
        arrow(xr, hole.top(), xr, hole.bottom(), "#2ecc71")
        qp.setPen(QtGui.QColor("#2ecc71"))
        qp.drawText(QtCore.QRectF(xr + 6, yc - 9, 64, 18),
                    QtCore.Qt.AlignVCenter, "高度＝Y")
        qp.end()
        lg = QtWidgets.QLabel()
        lg.setPixmap(pm)
        lg.setToolTip("間距＝孔的 X 方向尺寸；高度＝孔的 Y 方向尺寸")
        return lg

    def export_summary(self):
        """數據整理：依刀具尺寸（間距/高度 CAD 值，µm）把量測分成案件，
        輸出 Excel——各案件的 X間距/Y高度量測值(mm)、MAX/MIN/AVG、散佈圖。"""
        try:
            import openpyxl
            from openpyxl.chart import ScatterChart, Series, Reference
            from openpyxl.utils import get_column_letter
        except ImportError:
            QtWidgets.QMessageBox.warning(
                self, "缺少 openpyxl 套件",
                "輸出 Excel 需要 openpyxl。\n請重新執行 start_desktop.bat "
                "自動安裝，或手動 pip install openpyxl。")
            return
        need = ["間距(量測值)", "間距(CAD值)", "高度(量測值)", "高度(CAD值)"]
        miss = [c for c in need if c not in self.mdf.columns]
        if miss:
            QtWidgets.QMessageBox.warning(
                self, "數據整理", "缺少欄位：" + "、".join(miss))
            return
        sx = pd.to_numeric(self.mdf["間距(量測值)"], errors="coerce")
        sy = pd.to_numeric(self.mdf["高度(量測值)"], errors="coerce")
        cx = pd.to_numeric(self.mdf["間距(CAD值)"], errors="coerce")
        cy = pd.to_numeric(self.mdf["高度(CAD值)"], errors="coerce")
        valid = cx.notna() & cy.notna()
        keys = list(zip((cx * 1000).round(), (cy * 1000).round()))
        cases = []          # (間距um, 高度um, xs, ys) 依出現順序
        seen = []
        for k, v in zip(keys, valid):
            if v and k not in seen:
                seen.append(k)
        for k in seen:
            m = valid & pd.Series([kk == k for kk in keys],
                                  index=self.mdf.index)
            xs = sx[m].dropna().tolist()
            ys = sy[m].dropna().tolist()
            if xs or ys:
                cases.append((int(k[0]), int(k[1]), xs, ys))
        if not cases:
            QtWidgets.QMessageBox.warning(
                self, "數據整理", "沒有可整理的資料（CAD 值皆為空）。")
            return
        base = os.path.splitext(self.fname)[0] + "_數據整理.xlsx"
        p, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "輸出數據整理 Excel", base, "Excel (*.xlsx)")
        if not p:
            return
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "數據整理"
        cn = "一二三四五六七八九十"
        HID = 40                      # 隱藏的序號欄起點（供散佈圖 X 軸）
        for i, (ku, kv, xs, ys) in enumerate(cases):
            c0 = 1 + i * 3            # 資料欄：A/B、D/E、G/H…
            nm = cn[i] if i < len(cn) else str(i + 1)
            ws.cell(1, c0, f"案件{nm}_{ku}x{kv}")
            ws.cell(2, c0, f"X{i + 1}")
            ws.cell(2, c0 + 1, f"Y{i + 1}")
            for r, v in enumerate(xs, 3):
                ws.cell(r, c0, v)
            for r, v in enumerate(ys, 3):
                ws.cell(r, c0 + 1, v)
            ws.column_dimensions[get_column_letter(c0)].width = 10
            ws.column_dimensions[get_column_letter(c0 + 1)].width = 10
            # MAX / MIN / AVG 區塊（H/I、K/L…）
            s0 = 8 + i * 3
            for lab, row, fx, fy in (
                    ("MAX", 3, max, max), ("MIN", 5, min, min),
                    ("AVG", 7, (lambda a: sum(a) / len(a)),
                     (lambda a: sum(a) / len(a)))):
                ws.cell(row, s0, f"X{i + 1} {lab}")
                ws.cell(row, s0 + 1, f"Y{i + 1} {lab}")
                ws.cell(row + 1, s0, fx(xs) if xs else None)
                ws.cell(row + 1, s0 + 1, fy(ys) if ys else None)
            # 隱藏序號欄（圖表 X 軸用）
            ic = HID + i
            ws.cell(2, ic, f"idx{i + 1}")
            for r in range(max(len(xs), len(ys))):
                ws.cell(3 + r, ic, r)
            ws.column_dimensions[get_column_letter(ic)].hidden = True
            # 散佈圖：Xi / Yi（每案件一列，往下疊）
            row0 = 10 + i * 15
            for j, (lab, col, n) in enumerate(
                    ((f"X{i + 1}", c0, len(xs)),
                     (f"Y{i + 1}", c0 + 1, len(ys)))):
                if n == 0:
                    continue
                ch = ScatterChart()
                ch.title = lab
                ch.legend = None
                ch.width = 13.5
                ch.height = 7.2
                xref = Reference(ws, min_col=ic, min_row=3, max_row=2 + n)
                yref = Reference(ws, min_col=col, min_row=3, max_row=2 + n)
                ser = Series(yref, xref, title=lab)
                ser.marker.symbol = "circle"
                ser.marker.size = 4
                ser.graphicalProperties.line.noFill = True
                ch.series.append(ser)
                ws.add_chart(ch, f"{get_column_letter(7 + j * 7)}{row0}")
        try:
            wb.save(p)
        except Exception as e:  # noqa: BLE001
            QtWidgets.QMessageBox.warning(
                self, "輸出失敗",
                f"{e}\n\n若檔案正被 Excel 開啟，請先關閉再試。")
            return
        lines = "\n".join(
            f"　案件{cn[i] if i < len(cn) else i + 1}_{ku}x{kv}："
            f"X {len(xs)} 筆、Y {len(ys)} 筆"
            for i, (ku, kv, xs, ys) in enumerate(cases))
        QtWidgets.QMessageBox.information(
            self, "數據整理完成",
            f"已輸出：{os.path.basename(p)}\n\n共 {len(cases)} 個案件"
            f"（依 間距×高度 CAD 值分組，單位 µm）：\n{lines}")

    def _anchored_panels(self):
        """回傳這個量測檔已被錨定的面板編號集合（錨點以檔名為鍵）。"""
        done = set()
        for (key, rid, region, hidx) in self.app._anchors:
            if key != self.fname or rid not in self.ids:
                continue
            p = self.ids.index(rid)
            x, y = self.xv[p], self.yv[p]
            for bi, b in enumerate(self._panels):
                if (b["xlo"] - 0.3 <= x <= b["xhi"] + 0.3
                        and b["ylo"] - 0.3 <= y <= b["yhi"] + 0.3):
                    done.add(bi)
                    break
        return done

    def refresh_anchor_state(self):
        """依已錨定面板數，更新引導提示與『產生疊合圖』按鈕的可用狀態。"""
        done = len(self._anchored_panels())
        ok = done >= self.n_panels
        self.bov.setEnabled(ok)
        if ok:
            self.anchor_hint.setText(
                f"✅ 已錨定 {done}/{self.n_panels} 塊面板——可以按"
                "「🟥 產生疊合圖」了。")
            self.anchor_hint.setStyleSheet(
                "background:#22331f;border:1px solid #4caf50;"
                "border-radius:6px;padding:6px;")
        else:
            self.anchor_hint.setText(
                f"🔒 產生疊合圖前，請為每個面板各設一個錨點"
                f"（已完成 {done}/{self.n_panels} 塊）。\n"
                "步驟：① 在上方『量測中心座標分佈圖』點該面板一個矩形"
                "（角落最好）→ ② 切到『合併顯示』點它對應的孔"
                "→ ③ 按工具列「➕ 設面板錨點」。每塊各做一次。")
            self.anchor_hint.setStyleSheet(
                "background:#33291f;border:1px solid #d0a020;"
                "border-radius:6px;padding:6px;")

    def _make_dist(self):
        """把勾選的欄位各自用不同顏色畫進「各項分佈圖」，並切到該子分頁。
        右半邊（控制項/資料表）不切換。"""
        cols = self.checkbar.checked()
        self.left_tabs.setCurrentWidget(self.dist)
        if not cols:
            self.dist.set_series([])
            return
        names = list(self.mdf.columns)
        pal = make_palette(len(cols))
        series = []
        for j, ci in enumerate(cols):
            name = names[ci]
            y = pd.to_numeric(self.mdf[name], errors="coerce").to_numpy(float)
            series.append((name, y, pal[j % len(pal)]))
        self.dist.set_series(series)

    @staticmethod
    def _pf(s):
        try:
            return float(str(s).strip())
        except Exception:  # noqa: BLE001
            return 0.0

    def _over_mask(self):
        over = np.zeros(len(self.mdf), bool)
        active = False
        for col, (up_w, lo_w, mode) in self.bounds.items():
            up = self._pf(up_w.text())
            lo = self._pf(lo_w.text())
            if mode == "abs":
                # 間距/高度：量測值直接和上下限比較（0 = 不檢查該方向）
                val = pd.to_numeric(self.mdf[col], errors="coerce").to_numpy(float)
                if up != 0:
                    active = True
                    over = over | (val > up)
                if lo != 0:
                    active = True
                    over = over | (val < lo)
            else:
                # X/Y 中心：量測−CAD 的偏差和上下限比較（上限填正、下限填負）
                dev = pd.to_numeric(self.mdf[col], errors="coerce").to_numpy(float)
                if up > 0:
                    active = True
                    over = over | (dev > up)
                if lo < 0:
                    active = True
                    over = over | (dev < lo)
        return over, active

    def apply(self):
        self.app.meas_rot = float(self.rot_spin.value())
        over, active = self._over_mask()
        self.over = over
        normal = ~over
        series = []
        if normal.any():
            series.append({"name": "正常", "rx": self.xv[normal],
                           "ry": self.yv[normal], "color": "#1f77b4",
                           "ids": [self.ids[i] for i in np.where(normal)[0]],
                           "visible": True})
        if over.any():
            series.append({"name": "超規", "rx": self.xv[over],
                           "ry": self.yv[over], "color": "#d62728",
                           "ids": [self.ids[i] for i in np.where(over)[0]],
                           "visible": True})
        if not series:
            series = [{"name": "全部", "rx": self.xv, "ry": self.yv,
                       "color": "#1f77b4", "ids": self.ids, "visible": True}]
        self.panel.set_series(series)
        self.panel.flip = False
        self.panel.rot = self.app.meas_rot
        self.panel.draw()
        self.info.setText(
            f"超出規格 {int(over.sum())} / {len(self.mdf)} 個（紅）" if active
            else "未設定門檻")

    def _lock_meas_panel(self, pos):
        """鎖定量測中心座標分佈圖到第 pos 列（找到對應矩形編號的系列點）。"""
        rid = self.ids[pos]
        for s in self.panel.series:
            ids = s.get("ids")
            if ids is not None and rid in ids:
                self.panel.lock_series_point(s["name"], ids.index(rid))
                break

    def _on_chart_lock(self, name, idx):
        # 量測中心座標分佈圖被點 → 同步列表 + 各項分佈圖
        s = next((s for s in self.panel.series if s["name"] == name), None)
        if s is None or s.get("ids") is None:
            return
        rid = s["ids"][idx]
        if rid in self.ids:
            pos = self.ids.index(rid)
            highlight_table_row(self.table, pos)
            self.dist.lock_pos(pos)
            self._show(pos)
            self.app.sync_to_combined(self, pos)   # 同步鎖定合併顯示對應孔

    def _on_dist_lock(self, pos):
        # 各項分佈圖被點 → 同步列表 + 量測中心座標分佈圖
        if not (0 <= pos < len(self.ids)):
            return
        highlight_table_row(self.table, pos)
        self._lock_meas_panel(pos)
        self._show(pos)
        self.app.sync_to_combined(self, pos)

    def _on_table(self, idx):
        # 點列表 → 同步兩張圖（紅圈 + 放大）
        self._lock_meas_panel(idx)
        self.dist.lock_pos(idx)
        self._show(idx)
        self.app.sync_to_combined(self, idx)

    def lock_from_external(self, pos):
        """由合併顯示點孔反查而來，鎖定本量測分頁（不回呼合併顯示避免循環）。"""
        if not (0 <= pos < len(self.ids)):
            return
        self._lock_meas_panel(pos)
        self.dist.lock_pos(pos)
        highlight_table_row(self.table, pos)
        self._show(pos)

    def _on_header_clicked(self, section):
        cols = list(self.mdf.columns)
        if not (0 <= section < len(cols)):
            return
        name = cols[section]
        if section == 0:      # 矩形編號欄：顯示矩形總數
            self.info.setText(f"📊 {name}：共 {len(self.mdf)} 個矩形")
            return
        vals = pd.to_numeric(self.mdf[name], errors="coerce")
        n = int(vals.notna().sum())
        if n == 0:
            self.info.setText(f"📊 {name}：此欄無有效數值")
            return
        self.info.setText(
            f"📊 {name}　平均 = {vals.mean():.4f}　"
            f"（有效 {n} 筆；最小 {vals.min():.4f}、最大 {vals.max():.4f}）")

    def _show(self, pos):
        r = self.mdf.iloc[pos]

        def f(v):
            try:
                return f"{float(v):.4f}"
            except Exception:  # noqa: BLE001
                return "—"
        self.info.setText(
            f"🔒 矩形 {r['矩形編號']}　"
            f"X中心={f(r['X中心座標(量測值)'])}(差 {f(r['X中心座標(量測值-CAD值)'])})  "
            f"Y中心={f(r['Y中心座標(量測值)'])}(差 {f(r['Y中心座標(量測值-CAD值)'])})  "
            f"間距={f(r['間距(量測值)'])}(差 {f(r['間距(量測值-CAD值)'])})  "
            f"高度={f(r['高度(量測值)'])}(差 {f(r['高度(量測值-CAD值)'])})")


# ===================== 疊合圖分頁 =====================
class OverlayTab(QtWidgets.QWidget):
    def __init__(self, loaded, mtab, over, app):
        super().__init__()
        lay = QtWidgets.QVBoxLayout(self)
        self.panel = PlotPanel("座標檢視器 ＋ 超規紅點", label_prefix="")
        lay.addWidget(self.panel)

        cvx, cvy, series = [], [], []
        for name, df, xc, yc, color in loaded:
            if xc is None or yc is None:
                continue
            rx = pd.to_numeric(df[xc], errors="coerce").to_numpy(float)
            ry = pd.to_numeric(df[yc], errors="coerce").to_numpy(float)
            series.append({"name": name, "rx": rx, "ry": ry, "color": color,
                           "ids": None, "visible": True})
            cvx += rx[~np.isnan(rx)].tolist()
            cvy += ry[~np.isnan(ry)].tolist()
        f = align_measurement_to_cv(mtab.xv, mtab.yv, cvx, cvy)
        rids = [mtab.ids[i] for i in np.where(over)[0]]
        mrx, mry = [], []
        for x, y in zip(mtab.xv[over], mtab.yv[over]):
            a, b = f(x, y)
            mrx.append(a)
            mry.append(b)
        self.panel.set_series(series)
        self.panel.set_red(mrx, mry, rids)
        self.panel.flip = app.flip
        self.panel.rot = app.rot
        self.panel.draw()
        self.panel.info.setText(
            f"超規紅點 {len(mrx)} 個，已自動對映到座標檢視器（含鏡像偵測）；"
            "點圖鎖定、滾輪縮放；翻轉/旋轉沿用座標檢視器。")


# ===================== 延遲分頁 =====================
class NCTab(QtWidgets.QWidget):
    """NC 檔分頁：依 Operation 1~4 分色畫出加工路徑（灰虛線＝定位移動）。
    滾輪以游標為中心縮放、可拖曳平移。"""

    def __init__(self, segs, fname="", info=None):
        super().__init__()
        info = info or {}
        loops = info.get("loops", {})       # {op: 迴圈站點數}
        reps = info.get("cutrepeat")        # {op: CutRepeat 次數} 或 None
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 6)
        bar = QtWidgets.QHBoxLayout()
        rb = QtWidgets.QPushButton("⟲ 重置")
        bar.addWidget(rb)
        stats = {}
        for s in segs:
            stats.setdefault(s["op"], [0, 0])[0 if s["cut"] else 1] += 1
        parts = []
        for o in sorted(stats):
            c = NC_OP_COLORS.get(o, "#ffffff")
            seg_txt = f"加工 {stats[o][0]} 段"
            if o in loops:
                if reps and o in reps:
                    seg_txt += (f"、迴圈 {loops[o]} 處 × 每處重複 "
                                f"{reps[o]} 遍")
                else:
                    seg_txt += f"、迴圈 {loops[o]} 處（次數＝CutRepeat）"
            order = info.get("order") or []
            if o and 0 < o <= len(order) and order[o - 1] != o:
                oname = f"Operation {o}（NC 內編號 {order[o - 1]}）"
            elif o:
                oname = f"Operation {o}"
            else:
                oname = "未標示 Operation（白色）"
            parts.append(f"<span style='color:{c}'>■ {oname}"
                         f"（{seg_txt}）</span>")
        parts.append(f"<span style='color:{NC_MOVE_COLOR}'>-- 定位移動（非加工）"
                     "</span>")
        rep_note = ("" if reps else
                    "　※ 同資料夾找不到 Operation.csv，"
                    "迴圈實際次數（CutRepeat）未知")
        lbl = QtWidgets.QLabel(f"<b>檔案：{fname}</b>　" + "　".join(parts) +
                               "　（StartJob→AbortJob 之間為加工；"
                               "微孔振鏡批次不在 NC 內）" + rep_note)
        lbl.setTextFormat(QtCore.Qt.RichText)
        lbl.setWordWrap(True)
        bar.addWidget(lbl, 1)
        lay.addLayout(bar)

        self.plot = pg.PlotWidget()
        self.plot.setAspectLocked(True)
        self.plot.showGrid(x=True, y=True, alpha=0.2)
        self.plot.setTitle(f"NC Operation 路徑圖（{fname}）")
        self.plot.setLabel("bottom", "X (mm)")
        self.plot.setLabel("left", "Y (mm)")
        green = pg.mkPen((0, 160, 0), style=QtCore.Qt.DotLine)
        self.plot.addItem(pg.InfiniteLine(pos=0, angle=0, pen=green))
        self.plot.addItem(pg.InfiniteLine(pos=0, angle=90, pen=green))
        lay.addWidget(self.plot)
        rb.clicked.connect(lambda: self.plot.autoRange())

        # 依 (op, 是否加工) 聚合成單一路徑（NaN 分隔），繪圖效率高
        groups = {}
        for s in segs:
            groups.setdefault((s["op"], s["cut"]), []).append(s["pts"])
        # 先畫定位（灰虛線），再畫加工（各 Op 色蓋在上面）
        for cut_pass in (False, True):
            for (o, cut), plist in groups.items():
                if cut != cut_pass:
                    continue
                xs, ys = [], []
                for pts in plist:
                    xs += [p[0] for p in pts] + [np.nan]
                    ys += [p[1] for p in pts] + [np.nan]
                if cut:
                    pen = pg.mkPen(NC_OP_COLORS.get(o, "#ffffff"), width=2)
                else:
                    pen = pg.mkPen(NC_MOVE_COLOR, width=1,
                                   style=QtCore.Qt.DashLine)
                self.plot.plot(np.array(xs), np.array(ys), pen=pen,
                               connect="finite")
        self.plot.autoRange()


class CalPanel(QtWidgets.QWidget):
    """補償檔（.CAL）子分頁：同樣的 99×99 方格；點格子 → 右側顯示該格的
    X/Y 補償值（µm），並可輸入增減量暫存，最後匯出修改後的 .CAL。"""

    def __init__(self, cal, fname=""):
        super().__init__()
        self.cal = cal
        self.fname = fname
        self.deltas = {}           # {(row,col): (dx,dy)} 暫存增減（µm）
        self.sel_cells = []        # 已選取格 [(row,col),...]
        self.sel_rect = None       # (ix0, iy0, ix1, iy1) 0-based 格範圍
        self._anchor = None        # Shift 範圍選取起點 (ixc, iyc)
        g = cal["grid"]
        self.nrows, self.ncols = g.shape[0], g.shape[1]

        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 6)

        # ---- 左：方格 ----
        left = QtWidgets.QVBoxLayout()
        bar = QtWidgets.QHBoxLayout()
        rb = QtWidgets.QPushButton("⟲ 重置")
        bar.addWidget(rb)
        head = QtWidgets.QLabel(
            f"<b>補償檔：{fname}</b>　{self.ncols}×{self.nrows} 格、"
            "間距 1mm；點任一方格查看／增減該格補償值（單位 µm＝1/1000mm）。")
        head.setWordWrap(True)
        bar.addWidget(head, 1)
        left.addLayout(bar)
        self.plot = pg.PlotWidget()
        self.plot.setAspectLocked(True)
        self.plot.setLabel("bottom", "X (mm)")
        self.plot.setLabel("left", "Y (mm)")
        self.plot.setTitle(f"補償檔方格（{fname}）")
        left.addWidget(self.plot)
        rb.clicked.connect(lambda: self.plot.autoRange())
        lay.addLayout(left, 1)

        gx, gy = [], []
        nx, ny = self.ncols, self.nrows
        for i in range(nx + 1):
            gx += [i, i, np.nan]
            gy += [0, ny, np.nan]
        for j in range(ny + 1):
            gx += [0, nx, np.nan]
            gy += [j, j, np.nan]
        self.plot.plot(np.array(gx), np.array(gy),
                       pen=pg.mkPen("#3a3f47", width=1), connect="finite")
        cx, cy = nx / 2.0, ny / 2.0
        self.plot.plot([cx - 1, cx + 1, np.nan, cx, cx],
                       [cy, cy, np.nan, cy - 1, cy + 1],
                       pen=pg.mkPen("#00a000", width=2), connect="finite")
        # 原點十字軸線（綠色點線）：標示這是第一象限
        for ang in (0, 90):
            self.plot.addItem(pg.InfiniteLine(
                pos=0, angle=ang,
                pen=pg.mkPen((0, 160, 0), style=QtCore.Qt.DotLine)))
        self.hl = self.plot.plot([], [], pen=pg.mkPen("r", width=3))
        self.marks = pg.ScatterPlotItem(size=7, pen=None,
                                        brush=pg.mkBrush("#ffd43b"))
        self.plot.addItem(self.marks)
        self.plot.scene().sigMouseClicked.connect(self._on_click)
        self.plot.autoRange()

        # ---- 右：數值 + 增減欄位 ----
        right = QtWidgets.QVBoxLayout()
        right.addWidget(QtWidgets.QLabel("<b>🧭 補償值</b>"))
        self.info = QtWidgets.QLabel("點左圖任一方格…")
        self.info.setStyleSheet(
            "background:#23262b;border:1px solid #4a90d9;border-radius:8px;"
            "padding:12px;font-size:14px;")
        self.info.setMinimumWidth(230)
        self.info.setWordWrap(True)
        self.info.setAlignment(QtCore.Qt.AlignTop)
        right.addWidget(self.info)
        form = QtWidgets.QFormLayout()
        self.dx = QtWidgets.QDoubleSpinBox()
        self.dy = QtWidgets.QDoubleSpinBox()
        for sb in (self.dx, self.dy):
            sb.setRange(-1000.0, 1000.0)
            sb.setDecimals(3)
            sb.setSingleStep(0.1)
            sb.setSuffix(" µm")
        form.addRow("X 增減：", self.dx)
        form.addRow("Y 增減：", self.dy)
        right.addLayout(form)
        ab = QtWidgets.QPushButton("✔ 套用增減（暫存）")
        ab.clicked.connect(self._apply)
        right.addWidget(ab)
        self.mod_lbl = QtWidgets.QLabel("已修改 0 格")
        right.addWidget(self.mod_lbl)
        eb = QtWidgets.QPushButton("💾 匯出修改後 .CAL")
        eb.clicked.connect(self._export)
        right.addWidget(eb)
        note = QtWidgets.QLabel(
            "<b>📌 備註</b><br>"
            "補償檔皆以出射面量測結果為準，"
            "因X方向差一個負號，Y方向則是同號")
        note.setWordWrap(True)
        note.setStyleSheet(
            "background:#2e2a1f;border:1px solid #d0a020;border-radius:8px;"
            "padding:10px;color:#e6c96a;")
        right.addWidget(note)
        right.addStretch(1)
        lay.addLayout(right)

    def show_ref_cells(self, cells, src=""):
        """橙色虛線框標示「量測超規落點格」（由 DXF 方格頁疊合而來）。"""
        for it in getattr(self, "_ref_items", []):
            self.plot.removeItem(it)
        self._ref_items = []
        xs, ys = [], []
        for (i, j) in cells:
            xs += [i, i + 1, i + 1, i, i, np.nan]
            ys += [j, j, j + 1, j + 1, j, np.nan]
        if xs:
            it = self.plot.plot(
                np.array(xs), np.array(ys),
                pen=pg.mkPen("#ff8c42", width=2,
                             style=QtCore.Qt.DashLine),
                connect="finite")
            self._ref_items.append(it)
            self.mod_lbl.setText(
                f"已修改 {len(self.deltas)} 格（黃點）；"
                f"🟠 虛線框＝量測超規落點格（{src}，{len(cells)} 格）")

    # 方格座標(第一象限, iy 由下往上) ←→ CAL 列/行
    # 規則（依機台定義）：資料第 1 列第 1 個值＝方格最左下角，
    # 同一列往右排到第 99 個；下一列在上一列的正上方，依此類推。
    def _cell_to_rc(self, ixc, iyc):
        return iyc, ixc

    def _rc_to_cell(self, row, col):
        return col, row

    def _on_click(self, ev):
        vb = self.plot.getViewBox()
        p = vb.mapSceneToView(ev.scenePos())
        x, y = p.x(), p.y()
        if not (0 <= x < self.ncols and 0 <= y < self.nrows):
            return
        ixc, iyc = int(x), int(y)
        shift = bool(QtWidgets.QApplication.keyboardModifiers()
                     & QtCore.Qt.ShiftModifier)
        if shift and self._anchor is not None:
            ax, ay = self._anchor
            self._set_selection(min(ax, ixc), min(ay, iyc),
                                max(ax, ixc), max(ay, iyc))
        else:
            self._anchor = (ixc, iyc)
            self._set_selection(ixc, iyc, ixc, iyc)

    def select_range(self, ix0, iy0, ix1, iy1):
        """由外部（DXF 方格頁）跳轉選取：0-based 格範圍（含端點）。"""
        self._anchor = (ix0, iy0)
        self._set_selection(min(ix0, ix1), min(iy0, iy1),
                            max(ix0, ix1), max(iy0, iy1))

    def _set_selection(self, ix0, iy0, ix1, iy1):
        ix0 = max(0, min(ix0, self.ncols - 1))
        ix1 = max(0, min(ix1, self.ncols - 1))
        iy0 = max(0, min(iy0, self.nrows - 1))
        iy1 = max(0, min(iy1, self.nrows - 1))
        self.sel_rect = (ix0, iy0, ix1, iy1)
        self.sel_cells = [self._cell_to_rc(i, j)
                          for i in range(ix0, ix1 + 1)
                          for j in range(iy0, iy1 + 1)]
        self.hl.setData([ix0, ix1 + 1, ix1 + 1, ix0, ix0],
                        [iy0, iy0, iy1 + 1, iy1 + 1, iy0])
        d = self.deltas.get(self.sel_cells[0], (0.0, 0.0))
        self.dx.setValue(d[0])
        self.dy.setValue(d[1])
        self._show_info()

    def _show_info(self):
        if not self.sel_cells:
            return
        ix0, iy0, ix1, iy1 = self.sel_rect
        g = self.cal["grid"]
        if len(self.sel_cells) == 1:
            row, col = self.sel_cells[0]
            v = g[row, col]
            mx = self.cal["offc"] + col * self.cal["sdc"]
            my = self.cal["offr"] + row * self.cal["sdr"]
            d = self.deltas.get((row, col))
            txt = (f"X：第 <b>{ix0 + 1}</b> 格　Y：第 <b>{iy0 + 1}</b> 格<br>"
                   f"<span style='color:#9aa0a8'>CAL 第 {row + 1} 列、"
                   f"第 {col + 1} 行；機台座標 X={mx:.3f}、"
                   f"Y={my:.3f}<br>按住 Shift 點另一格＝矩形範圍選取"
                   f"</span><br><br>"
                   f"X 補償：<b>{v[0]:.3f}</b> µm<br>"
                   f"Y 補償：<b>{v[1]:.3f}</b> µm")
            if d is not None:
                txt += (f"<br><br><span style='color:#ffd43b'>暫存增減："
                        f"X {d[0]:+.3f}、Y {d[1]:+.3f} µm<br>"
                        f"修改後：X <b>{v[0] + d[0]:.3f}</b>、"
                        f"Y <b>{v[1] + d[1]:.3f}</b> µm</span>")
        else:
            vals = np.array([g[r, c, :2] for (r, c) in self.sel_cells])
            nmod = sum(1 for rc in self.sel_cells if rc in self.deltas)
            txt = (f"範圍選取：X 第 <b>{ix0 + 1}~{ix1 + 1}</b> 格、"
                   f"Y 第 <b>{iy0 + 1}~{iy1 + 1}</b> 格"
                   f"（共 <b>{len(self.sel_cells)}</b> 格）<br><br>"
                   f"X 補償 {vals[:, 0].min():.3f} ~ "
                   f"{vals[:, 0].max():.3f} µm<br>"
                   f"Y 補償 {vals[:, 1].min():.3f} ~ "
                   f"{vals[:, 1].max():.3f} µm<br><br>"
                   "下方輸入的增減會<b>套用到範圍內全部格位</b>"
                   "（整體偏移）。")
            if nmod:
                txt += (f"<br><span style='color:#ffd43b'>範圍內已有 "
                        f"{nmod} 格帶暫存增減（會被覆蓋）</span>")
        self.info.setText(txt)

    def _apply(self):
        if not self.sel_cells:
            QtWidgets.QMessageBox.information(
                self, "套用增減",
                "請先在左圖點選一個方格（按住 Shift 可做範圍選取）。")
            return
        dx, dy = self.dx.value(), self.dy.value()
        for rc in self.sel_cells:
            if dx == 0.0 and dy == 0.0:
                self.deltas.pop(rc, None)
            else:
                self.deltas[rc] = (dx, dy)
        self._refresh_marks()
        self._show_info()

    def _refresh_marks(self):
        xs, ys = [], []
        for (row, col) in self.deltas:
            ixc, iyc = self._rc_to_cell(row, col)
            xs.append(ixc + 0.5)
            ys.append(iyc + 0.5)
        self.marks.setData(x=xs, y=ys)
        self.mod_lbl.setText(f"已修改 {len(self.deltas)} 格（黃點標示）")

    def _export(self):
        base = re.sub(r"\.cal$", "", self.fname, flags=re.I) + "_edited.CAL"
        p, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "匯出修改後 .CAL", base, "CAL (*.CAL *.cal)")
        if not p:
            return
        # 保留原檔每一行原樣（含表頭、;Row 註解、:END、檔尾空行、欄寬對齊），
        # 只就地替換有修改的數值，欄位起始位置盡量維持原樣。
        g = self.cal["grid"]
        lines = list(self.cal["lines"])
        data_idx = self.cal["data_idx"]

        def fmt(v):
            if abs(v - round(v, 1)) < 5e-7:
                s = f"{v:.1f}"                 # 原檔慣用 1 位小數
            else:
                s = f"{v:.3f}".rstrip("0")
                if s.endswith("."):
                    s += "0"
            return "0.0" if s == "-0.0" else s

        rows = {}
        for (r, c), (dx, dy) in self.deltas.items():
            rows.setdefault(r, []).append((c, dx, dy))
        for r, mods in rows.items():
            li = data_idx[r]
            line = lines[li]
            cut = line.find(";")
            body, tail = ((line, "") if cut < 0
                          else (line[:cut], line[cut:]))
            toks = [(m.group(0), m.start())
                    for m in re.finditer(r"\S+", body)]
            newvals = {}
            for c, dx, dy in mods:
                if dx:
                    newvals[3 * c] = fmt(g[r, c, 0] + dx)
                if dy:
                    newvals[3 * c + 1] = fmt(g[r, c, 1] + dy)
            out = ""
            for k, (t, s0) in enumerate(toks):
                nt = newvals.get(k, t)
                pad = s0 - len(out)
                if out:
                    pad = max(pad, 1)       # token 之間至少一個空白
                out += " " * max(pad, 0) + nt
            if tail:
                out += " " * max(cut - len(out), 1) + tail
            lines[li] = out
        nl = "\r\n" if self.cal.get("crlf") else "\n"
        try:
            with open(p, "w", encoding="ascii", newline="") as fh:
                fh.write(nl.join(lines) + nl)
        except Exception as e:  # noqa: BLE001
            QtWidgets.QMessageBox.warning(self, "匯出失敗", str(e))
            return
        QtWidgets.QMessageBox.information(
            self, "匯出完成",
            f"已匯出：{os.path.basename(p)}\n"
            f"套用了 {len(self.deltas)} 格的增減；"
            "其餘內容與原檔逐字相同。")


class DXFTab(QtWidgets.QWidget):
    """DXF 分頁：固定第一象限 99×99、間距 1mm 方格；DXF 圖形中心
    自動鎖定到方格正中心 (49.5, 49.5)。點任一方格 → 右側顯示第幾個 X/Y。"""

    GRID_N = 99   # 99×99 格、每格 1mm，涵蓋 0~99mm

    def __init__(self, geo, fname=""):
        super().__init__()
        self.fname = fname
        self.cal_panel = None      # 載入補償檔後指向 CalPanel
        self.sel_a = None          # 選取起點格 (ix, iy) 0-based
        self.sel_b = None          # Shift 範圍選取終點格
        n = self.GRID_N
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(4, 4, 4, 4)
        self.sub = QtWidgets.QTabWidget()
        outer.addWidget(self.sub)
        view = QtWidgets.QWidget()
        lay = QtWidgets.QHBoxLayout(view)
        lay.setContentsMargins(8, 6, 8, 6)
        self.sub.addTab(view, "📏 DXF 方格")

        # ---- 左：繪圖 ----
        left = QtWidgets.QVBoxLayout()
        bar = QtWidgets.QHBoxLayout()
        rb = QtWidgets.QPushButton("⟲ 重置")
        bar.addWidget(rb)
        cb = QtWidgets.QPushButton("📂 載入補償檔 (.CAL)")
        cb.clicked.connect(self._load_cal)
        bar.addWidget(cb)
        head = QtWidgets.QLabel(
            f"<b>檔案：{fname}</b>　方格：第一象限 {n}×{n} 格、間距 1mm；"
            "DXF 中心已鎖定於方格正中心。點任一方格可查看格位。")
        head.setWordWrap(True)
        bar.addWidget(head, 1)
        left.addLayout(bar)

        self.plot = pg.PlotWidget()
        self.plot.setAspectLocked(True)
        self.plot.setLabel("bottom", "X (mm)")
        self.plot.setLabel("left", "Y (mm)")
        self.plot.setTitle(f"DXF ＋ {n}×{n} 方格（{fname}）")
        left.addWidget(self.plot)
        rb.clicked.connect(lambda: self.plot.autoRange())
        lay.addLayout(left, 1)

        # ---- 右：格位資訊 ----
        right = QtWidgets.QVBoxLayout()
        t = QtWidgets.QLabel("<b>🔍 方格格位</b>")
        right.addWidget(t)
        self.info = QtWidgets.QLabel("點左圖任一方格…<br>"
                                     "<span style='color:#9aa0a8'>按住 Shift "
                                     "點另一格＝矩形範圍選取</span>")
        self.info.setStyleSheet(
            "background:#23262b;border:1px solid #4a90d9;border-radius:8px;"
            "padding:14px;font-size:16px;")
        self.info.setMinimumWidth(190)
        self.info.setWordWrap(True)
        self.info.setAlignment(QtCore.Qt.AlignTop)
        right.addWidget(self.info)
        self.goto_btn = QtWidgets.QPushButton("➡ 移至補償檔對應格位")
        self.goto_btn.setEnabled(False)
        self.goto_btn.setToolTip("需先載入補償檔（.CAL）並選取格位")
        self.goto_btn.clicked.connect(self._goto_cal)
        right.addWidget(self.goto_btn)
        right.addStretch(1)
        lay.addLayout(right)

        # ---- 方格（NaN 分隔一次畫完）----
        gx, gy = [], []
        for i in range(n + 1):
            gx += [i, i, np.nan]
            gy += [0, n, np.nan]
            gx += [0, n, np.nan]
            gy += [i, i, np.nan]
        self.plot.plot(np.array(gx), np.array(gy),
                       pen=pg.mkPen("#3a3f47", width=1), connect="finite")
        # 方格中心十字
        cx = cy = n / 2.0
        self.plot.plot([cx - 1, cx + 1, np.nan, cx, cx],
                       [cy, cy, np.nan, cy - 1, cy + 1],
                       pen=pg.mkPen("#00a000", width=2), connect="finite")
        # 原點十字軸線（綠色點線）：標示這是第一象限
        for ang in (0, 90):
            self.plot.addItem(pg.InfiniteLine(
                pos=0, angle=ang,
                pen=pg.mkPen((0, 160, 0), style=QtCore.Qt.DotLine)))

        # ---- DXF 幾何：平移使其中心 = 方格中心 ----
        polys = geo.get("polys", [])
        pts = geo.get("points", [])
        allx = [p[0] for pl in polys for p in pl] + [p[0] for p in pts]
        ally = [p[1] for pl in polys for p in pl] + [p[1] for p in pts]
        self.gpts = (None, None)   # DXF 全部頂點（方格座標，供量測對齊）
        self.meas_cells = []       # 量測超規落點格
        self._meas_items = []      # 疊合圖項目（可重畫）
        if allx:
            dx = cx - (min(allx) + max(allx)) / 2.0
            dy = cy - (min(ally) + max(ally)) / 2.0
            xs, ys = [], []
            for pl in polys:
                xs += [p[0] + dx for p in pl] + [np.nan]
                ys += [p[1] + dy for p in pl] + [np.nan]
            if xs:
                self.plot.plot(np.array(xs), np.array(ys),
                               pen=pg.mkPen("#35b8ff", width=2),
                               connect="finite")
            if pts:
                sp = pg.ScatterPlotItem(
                    x=[p[0] + dx for p in pts], y=[p[1] + dy for p in pts],
                    size=4, pen=None, brush=pg.mkBrush("#35b8ff"))
                self.plot.addItem(sp)
            self.gpts = (
                np.array([p[0] + dx for pl in polys for p in pl]
                         + [p[0] + dx for p in pts], float),
                np.array([p[1] + dy for pl in polys for p in pl]
                         + [p[1] + dy for p in pts], float))

        # ---- 點選方格 → 紅框 + 顯示第幾個 X/Y ----
        self.hl = self.plot.plot([], [], pen=pg.mkPen("r", width=3))
        self.plot.scene().sigMouseClicked.connect(self._on_click)
        self.plot.autoRange()

    def show_meas_overlay(self, px, py, cells, src=""):
        """把量測超規點（已轉成方格座標）疊上來：紅點＋橙框標示落點格。"""
        for it in self._meas_items:
            self.plot.removeItem(it)
        self._meas_items = []
        self.meas_cells = sorted(cells)
        xs, ys = [], []
        for (i, j) in self.meas_cells:
            xs += [i, i + 1, i + 1, i, i, np.nan]
            ys += [j, j, j + 1, j + 1, j, np.nan]
        if xs:
            it = self.plot.plot(np.array(xs), np.array(ys),
                                pen=pg.mkPen("#ff8c42", width=2),
                                connect="finite")
            self._meas_items.append(it)
        sp = pg.ScatterPlotItem(x=list(px), y=list(py), size=6, pen=None,
                                brush=pg.mkBrush("r"))
        self.plot.addItem(sp)
        self._meas_items.append(sp)
        cl = "、".join(f"X{i + 1}/Y{j + 1}" for (i, j) in self.meas_cells[:24])
        more = "" if len(self.meas_cells) <= 24 else \
            f"<br>…共 {len(self.meas_cells)} 格"
        self.info.setText(
            f"🔴 超規疊合（{src}）<br>共 {len(px)} 點，"
            f"落在 <b>{len(self.meas_cells)}</b> 格：<br>"
            f"<span style='color:#ff8c42'>{cl}{more}</span>")
        if self.cal_panel is not None:
            self.cal_panel.show_ref_cells(self.meas_cells, src)

    def _on_click(self, ev):
        vb = self.plot.getViewBox()
        p = vb.mapSceneToView(ev.scenePos())
        x, y = p.x(), p.y()
        n = self.GRID_N
        if not (0 <= x < n and 0 <= y < n):
            return
        ix, iy = int(x), int(y)
        shift = bool(QtWidgets.QApplication.keyboardModifiers()
                     & QtCore.Qt.ShiftModifier)
        if shift and self.sel_a is not None:
            self.sel_b = (ix, iy)        # Shift＋點＝矩形範圍選取
        else:
            self.sel_a = (ix, iy)
            self.sel_b = None
        (ix0, iy0), (ix1, iy1) = self._sel_rect()
        self.hl.setData([ix0, ix1 + 1, ix1 + 1, ix0, ix0],
                        [iy0, iy0, iy1 + 1, iy1 + 1, iy0])
        if self.sel_b is None:
            self.info.setText(
                f"X：第 <b>{ix0 + 1}</b> 格<br>Y：第 <b>{iy0 + 1}</b> 格"
                f"<br><br><span style='color:#9aa0a8'>範圍 X {ix0}~{ix0 + 1}"
                f" mm、Y {iy0}~{iy0 + 1} mm<br>"
                "按住 Shift 點另一格＝矩形範圍選取</span>")
        else:
            nx_, ny_ = ix1 - ix0 + 1, iy1 - iy0 + 1
            self.info.setText(
                f"範圍選取：<br>X 第 <b>{ix0 + 1}~{ix1 + 1}</b> 格<br>"
                f"Y 第 <b>{iy0 + 1}~{iy1 + 1}</b> 格<br>"
                f"（{nx_}×{ny_}＝共 <b>{nx_ * ny_}</b> 格）")
        self._update_goto()

    def _sel_rect(self):
        ax, ay = self.sel_a
        bx, by = self.sel_b if self.sel_b is not None else self.sel_a
        return (min(ax, bx), min(ay, by)), (max(ax, bx), max(ay, by))

    def _update_goto(self):
        ok = self.sel_a is not None and self.cal_panel is not None
        self.goto_btn.setEnabled(ok)
        self.goto_btn.setToolTip(
            "" if ok else "需先載入補償檔（.CAL）並選取格位")

    def _goto_cal(self):
        """跳到補償檔子分頁，並把目前選取的格（或矩形範圍）同步選起來。"""
        if self.cal_panel is None or self.sel_a is None:
            return
        (ix0, iy0), (ix1, iy1) = self._sel_rect()
        self.cal_panel.select_range(ix0, iy0, ix1, iy1)
        self.sub.setCurrentWidget(self.cal_panel)

    def _load_cal(self):
        """載入補償檔（.CAL）→ 在本 DXF 分頁底下新增「補償檔」子分頁。"""
        p, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "選擇補償檔", "", "補償檔 (*.CAL *.cal);;所有檔案 (*)")
        if not p:
            return
        try:
            cal = parse_cal_file(p)
        except Exception as e:  # noqa: BLE001
            QtWidgets.QMessageBox.warning(
                self, "補償檔載入失敗",
                f"{os.path.basename(p)}\n\n{e}\n\n"
                "請確認是 Aerotech 2D 校正檔（含 :START2D 表頭與數值列）。")
            return
        # 移除舊的補償子分頁（同一時間只留一個）
        for i in range(self.sub.count() - 1, 0, -1):
            if self.sub.tabText(i).startswith("🧭"):
                self.sub.removeTab(i)
        self.cal_panel = CalPanel(cal, os.path.basename(p))
        self.sub.addTab(self.cal_panel, "🧭 補償檔")
        self.sub.setCurrentWidget(self.cal_panel)
        self._update_goto()
        if self.meas_cells:   # 已有量測超規疊合 → 同步標示到補償檔頁
            self.cal_panel.show_ref_cells(self.meas_cells, "量測超規")


class LazyTab(QtWidgets.QWidget):
    def __init__(self, builder):
        super().__init__()
        self._builder = builder
        self._built = False
        self.inner = None
        self._lay = QtWidgets.QVBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)

    def build(self):
        if not self._built:
            self._built = True
            self.inner = self._builder()
            self._lay.addWidget(self.inner)
        return self.inner


# ===================== 主視窗 =====================
class MainWindow(QtWidgets.QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("座標檢視器（桌面版）")
        self.resize(1320, 860)
        self.datasets = []
        self.meas_files = []      # list of (檔名, mdf)
        self.flip = False
        self.rot = 0.0
        self.meas_rot = 0.0
        self._combined_lazy = None   # 合併顯示的 LazyTab
        self._sync = None            # 疊合圖對齊參數（供量測→合併孔對應）
        self._anchors = []           # 分面板錨點：(meastab, rid, region, hole_idx)
        self._last_meas = None       # 最近點選的量測矩形 (meastab, rid)
        self._last_hole = None       # 最近點選的合併顯示孔 (region, idx)
        self._meas_tabs = []         # 目前的量測分頁（供更新錨點狀態）
        self._drill_loaded = False   # 是否已載入 DrillDataSet（依序隱藏才顯示）

        self.nc_files = []           # list of (檔名, segs)：NC Operation 路徑分頁
        self.dxf_files = []          # list of (檔名, geo)：DXF 方格對位分頁

        tb = self.addToolBar("main")
        tb.addAction("📁 上傳座標 CSV（可多選）", self.load_files)
        tb.addAction("📑 上傳 DrillDataSet（排序）", self.load_drill)
        tb.addAction("📐 上傳量測原始檔", self.load_meas)
        tb.addAction("📄 上傳 NC 檔", self.load_nc)
        tb.addAction("📏 載入 DXF 檔", self.load_dxf)
        # 伸縮空隔：把錨點/清除類按鈕推到工具列最右邊（與上傳類分開）
        _sp = QtWidgets.QWidget()
        _sp.setSizePolicy(QtWidgets.QSizePolicy.Expanding,
                          QtWidgets.QSizePolicy.Preferred)
        tb.addWidget(_sp)
        tb.addAction("➕ 設面板錨點", self.add_anchor)
        tb.addAction("🧹 清除錨點", self.clear_anchors)
        tb.addSeparator()
        tb.addAction("清除全部", self.clear_all)

        central = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(central)
        v.setContentsMargins(4, 4, 4, 4)
        v.setSpacing(4)
        # 可橫向捲動的分頁按鈕列（卷軸可拖曳）
        self.sel = QtWidgets.QScrollArea()
        self.sel.setFixedHeight(48)
        self.sel.setWidgetResizable(False)
        self.sel.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)
        self.sel.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        inner = QtWidgets.QWidget()
        self.sel_lay = QtWidgets.QHBoxLayout(inner)
        self.sel_lay.setContentsMargins(2, 2, 2, 2)
        self.sel_lay.setSpacing(3)
        self.sel_lay.setSizeConstraint(QtWidgets.QLayout.SetMinimumSize)
        self.sel.setWidget(inner)
        v.addWidget(self.sel)
        self.stack = QtWidgets.QStackedWidget()
        v.addWidget(self.stack, 1)
        self.setCentralWidget(central)
        self.btn_group = QtWidgets.QButtonGroup(self)
        self.btn_group.setExclusive(True)
        self._page_btn = {}

        self.status = self.statusBar()
        self.status.showMessage("請上傳座標 CSV 或量測原始檔")
        self.rebuild()

    def _clear_pages(self):
        for b in list(self.btn_group.buttons()):
            self.btn_group.removeButton(b)
        for w in list(getattr(self, "_page_wrap", {}).values()):
            self.sel_lay.removeWidget(w)
            w.deleteLater()
        while self.stack.count():
            w = self.stack.widget(0)
            self.stack.removeWidget(w)
            w.deleteLater()
        self._page_btn = {}
        self._page_wrap = {}

    def add_page(self, title, page, pos=None, select=False):
        """分頁鈕：大小剛好容納標題；除「說明/合併顯示」外，
        ✕ 關閉鈕放在分頁『內部』右側。"""
        btn = QtWidgets.QPushButton(title)
        btn.setCheckable(True)
        btn.setCursor(QtCore.Qt.PointingHandCursor)
        closable = title not in ("說明", "🔗 合併顯示")
        pad_r = 26 if closable else 12
        btn.setStyleSheet(
            f"QPushButton{{padding:5px {pad_r}px 5px 12px;border-radius:4px;}}"
            "QPushButton:checked{background:#3d6ea5;color:white;"
            "font-weight:bold;}")
        btn.setSizePolicy(QtWidgets.QSizePolicy.Fixed,
                          QtWidgets.QSizePolicy.Fixed)
        if closable:
            # ✕ 放在按鈕內部右側（按鈕右邊留 padding 容納）
            inl = QtWidgets.QHBoxLayout(btn)
            inl.setContentsMargins(0, 0, 4, 0)
            inl.setSpacing(0)
            inl.addStretch(1)
            cb = QtWidgets.QPushButton("✕", btn)
            cb.setFixedSize(18, 18)
            cb.setCursor(QtCore.Qt.PointingHandCursor)
            cb.setToolTip("關閉此分頁")
            cb.setStyleSheet(
                "QPushButton{border:none;border-radius:9px;color:#9aa0a8;"
                "background:transparent;padding:0;font-size:11px;}"
                "QPushButton:hover{background:#a33;color:white;}")
            cb.clicked.connect(lambda _=False, p=page: self.close_page(p))
            inl.addWidget(cb)
        self.btn_group.addButton(btn)
        self.stack.addWidget(page)
        self._page_btn[page] = btn
        if not hasattr(self, "_page_wrap"):
            self._page_wrap = {}
        self._page_wrap[page] = btn
        if pos is None:
            self.sel_lay.addWidget(btn)
        else:
            self.sel_lay.insertWidget(pos, btn)
        btn.clicked.connect(lambda: self._select(page))
        if select:
            self._select(page)
        return btn

    def close_page(self, page):
        """關閉單一分頁：依標題判斷要移除哪筆資料，或僅移除頁面（疊合圖）。"""
        btn = self._page_btn.get(page)
        title = btn.text() if btn is not None else ""
        if title.startswith("📐 "):
            name = title[2:]
            self.meas_files = [(n, m) for n, m in self.meas_files if n != name]
            self.rebuild()
        elif title.startswith("📄 "):
            name = title[2:]
            self.nc_files = [t for t in self.nc_files if t[0] != name]
            self.rebuild()
        elif title.startswith("📏 "):
            name = title[2:]
            self.dxf_files = [t for t in self.dxf_files if t[0] != name]
            self.rebuild()
        elif title == "🟥 疊合圖":
            self._remove_page(page)
            self._sync = None
        else:
            # 單一座標區域分頁：從資料集中移除該區域
            self.datasets = [d for d in self.datasets if d[0] != title]
            self._recolor()
            self.rebuild()

    def _remove_page(self, page):
        btn = self._page_btn.pop(page, None)
        wrap = getattr(self, "_page_wrap", {}).pop(page, None)
        if btn is not None:
            self.btn_group.removeButton(btn)
        if wrap is not None:
            self.sel_lay.removeWidget(wrap)
            wrap.deleteLater()
        self.stack.removeWidget(page)
        page.deleteLater()
        if self.stack.count():
            self._select(self.stack.widget(0))

    def _select(self, page):
        if isinstance(page, LazyTab):
            page.build()
        self.stack.setCurrentWidget(page)
        btn = self._page_btn.get(page)
        if btn is not None:
            btn.setChecked(True)

    def _warn(self, title, text):
        box = QtWidgets.QMessageBox(self)
        box.setIcon(QtWidgets.QMessageBox.Warning)
        box.setWindowTitle(title)
        box.setText(text)
        box.exec_()

    def load_files(self):
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(
            self, "選擇座標 CSV", "", "CSV (*.csv);;All (*)")
        if not paths:
            return
        errs = []
        for p in paths:
            name = os.path.basename(p)
            try:
                df = read_csv(p)
            except Exception as e:  # noqa: BLE001
                errs.append(f"• {name}\n    讀取失敗：{e}")
                continue
            xc, yc = find_xy_columns(df)
            if xc is None or yc is None:
                cols = "、".join(str(c) for c in list(df.columns)[:8]) or "（無）"
                errs.append(f"• {name}\n    找不到 X／Y 座標欄位。"
                            f"現有欄位：{cols}")
                continue
            self.datasets.append((name, df, xc, yc, "#1f77b4"))
        self._drill_loaded = False   # 新載入的座標打亂順序，需重新載 DrillDataSet
        self._recolor()
        self.rebuild()
        if errs:
            self._warn("座標 CSV 載入失敗", "以下檔案無法載入：\n\n" + "\n".join(errs))

    def load_drill(self):
        if not self.datasets:
            self._warn("請先上傳座標 CSV",
                       "要依 DrillDataSet 排序前，請先上傳至少一個座標 CSV。")
            return
        p, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "選擇 DrillDataSet", "", "CSV (*.csv);;All (*)")
        if not p:
            return
        order = parse_drill_order(p)
        if not order:
            self._warn("DrillDataSet 載入失敗",
                       f"{os.path.basename(p)}\n\n"
                       "讀不到 ArrayName 或 FilePath 欄位，無法取得加工順序。\n"
                       "請確認這是 DrillDataSet 檔（需含 ArrayName 或 FilePath 欄）。")
            return
        rank = {nm: i for i, nm in enumerate(order)}
        matched = sum(1 for d in self.datasets if _basename(d[0]) in rank)
        if matched == 0:
            self._warn(
                "DrillDataSet 與座標檔對不上",
                f"{os.path.basename(p)} 讀到 {len(order)} 個區域，但沒有一個"
                "和目前載入的座標檔名對得上，順序未套用、依序隱藏也不會啟用。\n\n"
                f"DrillDataSet 的區域名（例）：{order[0]}\n"
                f"載入的座標檔名（例）：{_basename(self.datasets[0][0])}\n\n"
                "請確認 DrillDataSet 的區域名與座標 CSV 檔名一致"
                "（例如同一組 89x70_250um-… ）。")
            return
        self.datasets.sort(key=lambda d: rank.get(_basename(d[0]), len(rank) + 1))
        self._recolor()
        self._drill_loaded = True    # 依序隱藏按鈕解鎖
        self.rebuild()
        note = "" if matched == len(self.datasets) else \
            f"（{len(self.datasets) - matched} 個座標檔在 DrillDataSet 找不到，排在最後）"
        self.status.showMessage(
            f"已依 DrillDataSet 排序（{matched}/{len(self.datasets)}）{note}")

    def _recolor(self):
        pal = make_palette(len(self.datasets))
        self.datasets = [(n, df, xc, yc, pal[i % len(pal)])
                         for i, (n, df, xc, yc, _c) in enumerate(self.datasets)]

    def load_meas(self):
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(
            self, "選擇量測原始檔（可多選）", "",
            "量測檔 (*.csv *.xlsx *.xlsm *.xls);;CSV (*.csv);;"
            "Excel (*.xlsx *.xlsm *.xls);;所有檔案 (*)")
        if not paths:
            return
        errs = []
        for p in paths:
            name = os.path.basename(p)
            try:
                mdf = parse_measurement_file(p)
            except Exception as e:  # noqa: BLE001
                errs.append(f"• {name}\n    解析發生錯誤：{e}")
                continue
            if mdf.empty:
                errs.append(f"• {name}\n    {diagnose_meas(p)}")
                continue
            self.meas_files.append((name, mdf))
        self.status.showMessage(f"已載入 {len(self.meas_files)} 個量測檔")
        self.rebuild()
        if errs:
            self._warn("量測原始檔載入失敗", "以下檔案無法載入：\n\n" + "\n".join(errs))

    def load_nc(self):
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(
            self, "選擇 NC 檔（可多選）", "", "NC (*.nc);;所有檔案 (*)")
        if not paths:
            return
        errs = []
        for p in paths:
            name = os.path.basename(p)
            try:
                segs = parse_nc_file(p)
            except Exception as e:  # noqa: BLE001
                errs.append(f"• {name}\n    解析發生錯誤：{e}")
                continue
            if not segs:
                errs.append(f"• {name}\n    檔案裡找不到 Operation 區段的"
                            "數值 G 碼座標（可能不是 LCH 加工 .nc）。")
                continue
            order = nc_operation_order(p)
            info = {"loops": parse_nc_loops(p),
                    "cutrepeat": find_nc_cutrepeat(p, order),
                    "order": order}
            self.nc_files = [t for t in self.nc_files if t[0] != name]
            self.nc_files.append((name, segs, info))
            last = name
        self.rebuild()
        if errs:
            self._warn("NC 檔載入失敗", "以下檔案無法載入：\n\n" + "\n".join(errs))
        else:
            self.status.showMessage(f"已載入 {len(self.nc_files)} 個 NC 檔")
        # 自動切換到最新載入的 NC 分頁，並把分頁鈕捲進可視範圍
        try:
            for page, btn in self._page_btn.items():
                if btn.text() == "📄 " + last:
                    self._select(page)
                    QtCore.QTimer.singleShot(
                        0, lambda b=btn: self.sel.ensureWidgetVisible(b))
                    break
        except Exception:  # noqa: BLE001
            pass

    def load_dxf(self):
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(
            self, "選擇 DXF 檔（可多選）", "", "DXF (*.dxf);;所有檔案 (*)")
        if not paths:
            return
        errs = []
        last = None
        for p in paths:
            name = os.path.basename(p)
            try:
                geo = parse_dxf_file(p)
            except ImportError:
                self._warn("缺少 ezdxf 套件",
                           "讀取 DXF 需要 ezdxf 套件。\n\n"
                           "請關閉程式後重新執行 start_desktop.bat，"
                           "會自動安裝；或手動執行：pip install ezdxf")
                return
            except Exception as e:  # noqa: BLE001
                errs.append(f"• {name}\n    解析失敗：{e}")
                continue
            if not geo["polys"] and not geo["points"]:
                errs.append(f"• {name}\n    檔案裡找不到可繪製的圖元"
                            "（LINE/POLYLINE/CIRCLE/ARC/POINT…）。")
                continue
            self.dxf_files = [t for t in self.dxf_files if t[0] != name]
            self.dxf_files.append((name, geo))
            last = name
        self.rebuild()
        if errs:
            self._warn("DXF 檔載入失敗",
                       "以下檔案無法載入：\n\n" + "\n".join(errs))
        # 自動切換到最新載入的 DXF 分頁
        try:
            for page, btn in self._page_btn.items():
                if btn.text() == "📏 " + last:
                    self._select(page)
                    QtCore.QTimer.singleShot(
                        0, lambda b=btn: self.sel.ensureWidgetVisible(b))
                    break
        except Exception:  # noqa: BLE001
            pass

    def clear_all(self):
        self.datasets = []
        self.meas_files = []
        self.nc_files = []
        self.dxf_files = []
        self._drill_loaded = False
        self.rebuild()

    def show_overlay(self, meastab):
        if not self.datasets:
            self.status.showMessage("疊合圖需要先上傳座標 CSV")
            return
        # 收集所有孔座標 + 每個孔所屬區域（供配準與矩形→孔對應）
        hx, hy, hmeta = [], [], []
        for nm, df, xc, yc, _c in self.datasets:
            if xc is None or yc is None:
                continue
            xa = pd.to_numeric(df[xc], errors="coerce").to_numpy(float)
            ya = pd.to_numeric(df[yc], errors="coerce").to_numpy(float)
            hx.append(xa)
            hy.append(ya)
            hmeta.extend((nm, j) for j in range(len(xa)))
        if not hx:
            self.status.showMessage("座標 CSV 沒有可用的 X/Y 欄")
            return
        hx = np.concatenate(hx)
        hy = np.concatenate(hy)
        # 解析此量測檔的面板錨點（量測矩形 ↔ 孔）
        anchors = self._resolve_anchors(meastab)
        # 錨點壞掉（載檔後區域被移除、矩形缺座標等）→ 明講，不悄悄退回自動配準
        if getattr(self, "_anchor_issues", None):
            self._warn("部分錨點已失效",
                       "以下錨點目前無效，將不會用於對位：\n\n• "
                       + "\n• ".join(self._anchor_issues)
                       + "\n\n請重新設定這些錨點（點量測矩形 → 點對應孔 → "
                         "按「➕ 設面板錨點」）。")
        # 檢查每個面板都有錨點；缺錨點的面板會退用整體轉換，位置可能不準
        n_want = getattr(meastab, "n_panels", 1)
        if anchors and len(anchors) < n_want:
            self._warn("錨點數不足",
                       f"此量測檔偵測到 {n_want} 塊面板，但目前有效錨點只有 "
                       f"{len(anchors)} 個。\n缺錨點的面板會用整體自動配準，"
                       "可能出現整排位移。建議補齊每塊面板的錨點再產生。")
        if anchors:
            self.status.showMessage(f"分面板錨點對位中…（{len(anchors)} 個錨點）")
            QtWidgets.QApplication.processEvents()
            T = register_meas_panels(meastab.xv, meastab.yv, hx, hy, anchors)
            qlines = "\n".join("　" + s for s in getattr(T, "diag", []))
            info = (f"分面板錨點對位結果（{len(anchors)} 個錨點）：\n\n"
                    f"{qlines}\n\n")
            low = [s for s in getattr(T, "diag", [])
                   if "擬合" in s and float(s.split("擬合 ")[1].split("%")[0]) < 75]
            if low or any("⚠" in s for s in getattr(T, "diag", [])):
                info += ("⚠ 有面板擬合率偏低或缺錨點——該面板的錨點可能"
                         "點錯孔（或矩形選錯），建議重設該面板錨點。\n\n")
            info += "要產生疊合圖嗎？"
            fmsg = f"分面板錨點對位（{len(anchors)} 錨點）"
        else:
            # 自動配準：找旋轉(+水平翻轉+微平移)讓最多量測點落在孔上
            self.status.showMessage("自動配準中…")
            QtWidgets.QApplication.processEvents()
            reg = register_meas_to_cv(meastab.xv, meastab.yv, hx, hy)
            if reg is None:
                self._warn("疊合圖", "無法配準（資料不足）。")
                return
            T = reg["T"]
            frac = reg["frac"]
            info = (f"自動配準結果：\n\n"
                    f"　旋轉 {reg['deg']:.2f}°、"
                    f"{'需水平翻轉' if reg['flip'] else '不需翻轉'}\n"
                    f"　擬合率 {frac * 100:.1f}%（量測點落在孔上的比例）\n\n")
            if frac >= 0.75:
                info += "擬合良好，要產生疊合圖嗎？"
            else:
                info += ("⚠ 擬合率偏低（未達 75%）——密集孔陣列自動配準可能"
                         "選錯相位（上半對、下半錯）。\n若如此，請用工具列的"
                         "「➕ 設面板錨點」為每個面板各設一個錨點再產生。仍要產生嗎？")
            fmsg = f"自動配準 擬合率 {frac * 100:.1f}%"
        box = QtWidgets.QMessageBox(self)
        box.setIcon(QtWidgets.QMessageBox.Question)
        box.setWindowTitle("產生疊合圖")
        box.setText(info)
        box.setStandardButtons(
            QtWidgets.QMessageBox.Ok | QtWidgets.QMessageBox.Cancel)
        box.setDefaultButton(QtWidgets.QMessageBox.Ok)
        box.button(QtWidgets.QMessageBox.Ok).setText("確定")
        box.button(QtWidgets.QMessageBox.Cancel).setText("取消")
        if box.exec_() != QtWidgets.QMessageBox.Ok:
            self.status.showMessage("已取消")
            return
        # 移除舊的疊合圖頁
        for page, btn in list(self._page_btn.items()):
            if btn.text() == "🟥 疊合圖":
                self._remove_page(page)
                break
        # 超規紅點 = 轉換後的座標
        over = meastab.over
        idxs = np.where(over)[0]
        rids = [meastab.ids[i] for i in idxs]
        rx, ry = T(meastab.xv[over], meastab.yv[over])
        red = {"rx": np.asarray(rx, float), "ry": np.asarray(ry, float),
               "ids": rids}
        page = CoordTab(self.datasets, True, self, red=red,
                        title="座標檢視器 ＋ 超規紅點")
        self.add_page("🟥 疊合圖", page, pos=1, select=True)
        self.status.showMessage(f"疊合圖：{fmsg}、超規紅點 {len(rids)} 個")
        # 快取轉換 + 每個量測矩形對映到的孔座標（供雙向鎖定）
        mcx, mcy = T(meastab.xv, meastab.yv)
        self._sync = {"meastab": meastab, "T": T,
                      "hx": hx, "hy": hy, "hmeta": hmeta,
                      "mcx": np.asarray(mcx, float),
                      "mcy": np.asarray(mcy, float)}

    def _resolve_anchors(self, meastab):
        """把此 meastab 的錨點解析成 (ax, ay, cvx, cvy) 清單。
        錨點以檔名為鍵，rebuild 後仍有效；壞掉的錨點記進 self._anchor_issues。"""
        out = []
        self._anchor_issues = []
        for (key, rid, region, hidx) in self._anchors:
            if key != meastab.fname:
                continue
            if rid not in meastab.ids:
                self._anchor_issues.append(f"矩形 {rid} 不在此量測檔中")
                continue
            p = meastab.ids.index(rid)
            ax, ay = float(meastab.xv[p]), float(meastab.yv[p])
            if not (np.isfinite(ax) and np.isfinite(ay)):
                self._anchor_issues.append(f"矩形 {rid} 沒有中心座標（缺值）")
                continue
            ds = next((d for d in self.datasets if d[0] == region), None)
            if ds is None:
                self._anchor_issues.append(
                    f"錨點區域 {region} 已不在載入的座標檔中")
                continue
            _n, df, xc, yc, _c = ds
            if xc is None or yc is None or not (0 <= hidx < len(df)):
                self._anchor_issues.append(
                    f"{region} 第 {hidx} 孔不存在（該檔只有 {len(df)} 孔）")
                continue
            cvx = float(pd.to_numeric(df[xc], errors="coerce").iloc[hidx])
            cvy = float(pd.to_numeric(df[yc], errors="coerce").iloc[hidx])
            if not (np.isfinite(cvx) and np.isfinite(cvy)):
                self._anchor_issues.append(f"{region} 第 {hidx} 孔座標無效")
                continue
            out.append((ax, ay, cvx, cvy))
        return out

    def add_anchor(self):
        """把最近點選的量測矩形 ↔ 合併顯示孔，設為該面板的錨點。"""
        if self._last_meas is None or self._last_hole is None:
            self._warn("設面板錨點",
                       "步驟：\n1. 在『量測中心座標分佈圖』點一個矩形\n"
                       "2. 到『合併顯示』點它對應的孔\n3. 再按「➕ 設面板錨點」")
            return
        mtab, rid = self._last_meas
        region, idx = self._last_hole
        # 檢查錨點矩形是否有中心座標（NaN 的錨點無效）
        if rid in mtab.ids:
            pp = mtab.ids.index(rid)
            if not (np.isfinite(mtab.xv[pp]) and np.isfinite(mtab.yv[pp])):
                self._warn("設面板錨點",
                           f"矩形 {rid} 沒有 X/Y 中心座標（量測缺值），"
                           "不能當錨點，請改選其他矩形。")
                return
        # 錨點以「檔名」為鍵儲存，之後載入其他檔案（rebuild）仍有效
        key = mtab.fname
        self._anchors = [a for a in self._anchors
                         if not (a[0] == key and a[1] == rid)]
        self._anchors.append((key, rid, region, idx))
        self._refresh_anchor_states()
        self.status.showMessage(
            f"已設錨點：矩形 {rid} ↔ {region} 第 {idx} 孔"
            f"（共 {len(self._anchors)} 個）。每個面板各設一個後按「產生疊合圖」。")

    def clear_anchors(self):
        self._anchors = []
        self._refresh_anchor_states()
        self.status.showMessage("已清除所有面板錨點")

    def _refresh_anchor_states(self):
        for mt in getattr(self, "_meas_tabs", []):
            try:
                mt.refresh_anchor_state()
            except Exception:  # noqa: BLE001
                pass

    def sync_to_combined(self, meastab, pos):
        """點量測矩形 → 用配準轉換換算座標、找最近孔、在合併顯示鎖定對應孔。"""
        if 0 <= pos < len(meastab.ids):
            self._last_meas = (meastab, meastab.ids[pos])   # 記錄供設錨點
        s = self._sync
        if s is None or s.get("meastab") is not meastab or s.get("hx") is None:
            return
        if not (0 <= pos < len(meastab.xv)):
            return
        mx, my = meastab.xv[pos], meastab.yv[pos]
        if not (np.isfinite(mx) and np.isfinite(my)):
            return
        cx, cy = s["T"](mx, my)
        cx, cy = float(cx), float(cy)
        d2 = (s["hx"] - cx) ** 2 + (s["hy"] - cy) ** 2
        d2 = np.where(np.isfinite(d2), d2, np.inf)
        k = int(np.argmin(d2))
        if not np.isfinite(d2[k]):
            return
        name, idx = s["hmeta"][k]
        ct = self._combined_lazy.build() if self._combined_lazy else None
        if ct is None:
            return
        ct.lock_hole(name, idx)
        rid = meastab.ids[pos]
        self.status.showMessage(
            f"矩形 {rid} → {name} 第 {idx} 個孔（合併顯示已鎖定）")

    def sync_to_meas(self, region, idx):
        """點合併顯示的孔 → 反查最近的量測矩形，鎖定量測分頁（雙向鎖定）。"""
        s = self._sync
        if s is None or s.get("mcx") is None:
            return
        ds = next((d for d in self.datasets if d[0] == region), None)
        if ds is None:
            return
        _n, df, xc, yc, _c = ds
        if xc is None or yc is None or not (0 <= idx < len(df)):
            return
        hx0 = float(pd.to_numeric(df[xc], errors="coerce").iloc[idx])
        hy0 = float(pd.to_numeric(df[yc], errors="coerce").iloc[idx])
        d2 = (s["mcx"] - hx0) ** 2 + (s["mcy"] - hy0) ** 2
        d2 = np.where(np.isfinite(d2), d2, np.inf)
        pos = int(np.argmin(d2))
        if not np.isfinite(d2[pos]):
            return
        meastab = s["meastab"]
        meastab.lock_from_external(pos)
        rid = meastab.ids[pos]
        self.status.showMessage(
            f"{region} 第 {idx} 個孔 → 矩形 {rid}（量測分頁已鎖定）")

    def overlay_meas_on_dxf(self, meastab):
        """把量測的超規紅點疊到 DXF 方格頁：
        自動搜尋 8 個方向（旋轉 0/90/180/270° × 是否鏡像，以面板外框
        配對打分），整體中心對齊 DXF 中心後，標示超規點落在哪幾格。"""
        if not self.dxf_files:
            self._warn("超規疊到 DXF 方格",
                       "請先用工具列「📏 載入 DXF 檔」載入 DXF。")
            return
        mx, my = meastab.xv, meastab.yv
        okm = np.isfinite(mx) & np.isfinite(my)
        over = meastab.over & okm
        if not bool(over.any()):
            self._warn("超規疊到 DXF 方格",
                       "目前沒有超規紅點——請先設定上下限並按「套用標紅」。")
            return
        names = [t[0] for t in self.dxf_files]
        name = names[0]
        if len(names) > 1:
            name, okd = QtWidgets.QInputDialog.getItem(
                self, "選擇 DXF", "要疊到哪個 DXF 分頁？", names, 0, False)
            if not okd:
                return
        page = next((pg_ for pg_, b in self._page_btn.items()
                     if b.text() == "📏 " + name), None)
        if page is None:
            return
        dxftab = page.build() if isinstance(page, LazyTab) else page
        gx, gy = dxftab.gpts
        if gx is None or not len(gx):
            self._warn("超規疊到 DXF 方格", "此 DXF 沒有可對齊的圖元。")
            return
        ax, ay = mx[okm], my[okm]
        mcx = (ax.min() + ax.max()) / 2.0
        mcy = (ay.min() + ay.max()) / 2.0
        mblocks = _cluster_blocks(ax, ay)
        dall = _cluster_blocks(gx, gy)
        if not mblocks or not dall:
            self._warn("超規疊到 DXF 方格", "無法辨識面板區塊。")
            return
        # 平移基準：只用「面板」區塊中心（濾掉基準圓等小圖塊，避免拉偏）
        amax = max((b["xhi"] - b["xlo"]) * (b["yhi"] - b["ylo"])
                   for b in dall)
        dblocks = [b for b in dall
                   if (b["xhi"] - b["xlo"]) * (b["yhi"] - b["ylo"])
                   >= 0.3 * amax]
        dcx = float(np.mean([(b["xlo"] + b["xhi"]) / 2 for b in dblocks]))
        dcy = float(np.mean([(b["ylo"] + b["yhi"]) / 2 for b in dblocks]))
        mcen = np.array([[(b["xlo"] + b["xhi"]) / 2,
                          (b["ylo"] + b["yhi"]) / 2] for b in mblocks])
        # 方向評分：DXF 面板輪廓頂點被量測點覆蓋的比例
        # （面板邊緣的小特徵只有方向正確才蓋得住 → 可分辨鏡像/180°）
        dpx = np.concatenate([b["px"] for b in dblocks])
        dpy = np.concatenate([b["py"] for b in dblocks])

        def orient_xy(xs, ys, rot, mir):
            X = (np.asarray(xs, float) - mcx) * (-1.0 if mir else 1.0)
            Y = np.asarray(ys, float) - mcy
            for _ in range(rot // 90):
                X, Y = -Y, X
            return X, Y

        cell = 0.25
        sub = np.linspace(0, len(ax) - 1, min(len(ax), 8000)).astype(int)
        best = (-1.0, 0, False, 0.0, 0.0)
        for rot in (0, 90, 180, 270):
            for mir in (False, True):
                Xc, Yc = orient_xy(mcen[:, 0], mcen[:, 1], rot, mir)
                tx = dcx - float(np.mean(Xc))
                ty = dcy - float(np.mean(Yc))
                X, Y = orient_xy(ax[sub], ay[sub], rot, mir)
                X = X + tx
                Y = Y + ty
                x0, y0 = X.min() - cell, Y.min() - cell
                nx = int((X.max() - x0) / cell) + 3
                ny2 = int((Y.max() - y0) / cell) + 3
                occ = np.zeros((nx, ny2), bool)
                occ[((X - x0) / cell).astype(int),
                    ((Y - y0) / cell).astype(int)] = True
                jx = ((dpx - x0) / cell).astype(int)
                jy = ((dpy - y0) / cell).astype(int)
                m = (jx >= 1) & (jx < nx - 1) & (jy >= 1) & (jy < ny2 - 1)
                hit = np.zeros(int(m.sum()), bool)
                jxm, jym = jx[m], jy[m]
                for ddx in (-1, 0, 1):
                    for ddy in (-1, 0, 1):
                        hit |= occ[jxm + ddx, jym + ddy]
                score = float(hit.sum()) / max(len(jx), 1)
                if score > best[0]:
                    best = (score, rot, mir, tx, ty)
        score, rot, mir, tx, ty = best
        px, py = orient_xy(mx[over], my[over], rot, mir)
        px = px + tx
        py = py + ty
        n = dxftab.GRID_N
        cells = {(int(x), int(y)) for x, y in zip(px, py)
                 if 0 <= x < n and 0 <= y < n}
        dxftab.show_meas_overlay(px, py, cells, meastab.fname)
        self._select(page)
        msg = (f"超規疊合完成：自動方向＝旋轉 {rot}°"
               f"{'＋鏡像' if mir else ''}（輪廓覆蓋率 {score * 100:.0f}%）；"
               f"{int(over.sum())} 點 → {len(cells)} 格"
               "（補償檔頁同步以橙色虛線框標示）")
        self.status.showMessage(msg)
        if score < 0.5:
            self._warn("疊合方向可能不準",
                       f"自動對齊的輪廓覆蓋率僅 {score * 100:.0f}%，"
                       "方向判斷可能不可靠，請目視確認紅點位置是否合理。")

    def rebuild(self):
        self._clear_pages()
        self._combined_lazy = None
        self._sync = None
        self._meas_tabs = []
        first = None
        # 分頁順序：合併顯示 → 量測檔 → NC 檔 → 各區域單獨顯示
        if self.datasets:
            merged = LazyTab(lambda: CoordTab(self.datasets, True, self))
            self._combined_lazy = merged
            self.add_page("🔗 合併顯示", merged)
            first = merged
        for fname, mdf in self.meas_files:
            mt = MeasTab(mdf, self, fname)
            self._meas_tabs.append(mt)
            self.add_page("📐 " + fname, mt)
            if first is None:
                first = mt
        for fname, segs, info in self.nc_files:
            page = LazyTab(lambda s=segs, f=fname, i=info: NCTab(s, f, i))
            self.add_page("📄 " + fname, page)
            if first is None:
                first = page
        for fname, geo in self.dxf_files:
            page = LazyTab(lambda g=geo, f=fname: DXFTab(g, f))
            self.add_page("📏 " + fname, page)
            if first is None:
                first = page
        for d in self.datasets:
            self.add_page(d[0],
                          LazyTab(lambda d=d: CoordTab([d], False, self)))
        if self.stack.count() == 0:
            inner = QtWidgets.QWidget()
            grid = QtWidgets.QGridLayout(inner)
            grid.setContentsMargins(28, 14, 28, 20)
            grid.setHorizontalSpacing(24)
            grid.setVerticalSpacing(20)
            style = ("font-size:14px; line-height:1.75; background:#23262b;"
                     "border:1px solid #3a3f47; border-radius:10px;")

            def cell(title, html):
                w = QtWidgets.QLabel(
                    f"<div style='{style} padding:14px;'>"
                    f"<span style='font-size:15px; color:#6ab7ff;'>"
                    f"<b>{title}</b></span>"
                    f"<hr style='border:none; border-top:1px solid #3a3f47;'>"
                    f"{html}</div>")
                w.setTextFormat(QtCore.Qt.RichText)
                w.setWordWrap(True)
                w.setAlignment(QtCore.Qt.AlignTop | QtCore.Qt.AlignLeft)
                return w

            head = QtWidgets.QLabel(
                "<div style='font-size:19px;'><b>📖 使用說明</b>　"
                "<span style='font-size:13px; color:#9aa0a8;'>"
                "依序：載入座標 → 排序 → 量測分析 → 疊合對照；"
                "NC／DXF 為獨立檢視功能</span></div>")
            grid.addWidget(head, 0, 0, 1, 3)

            c1 = cell(
                "📁 上傳座標 CSV（可多選）",
                "上傳 LCH 加工 case 的微孔座標檔案，位於 ProgramObjects "
                "資料夾內（ex：69x71_250um-aliceblue.csv）。<br><br>"
                "合併顯示或各檔分頁檢視；點圖上的點或右側列表即可鎖定、"
                "放大並紅圈標示，右側清單會自動展開並捲到對應列。")
            c2 = cell(
                "📑 上傳 DrillDataSet（排序）",
                "DrillDataSet.csv 是 LCH 微孔加工區域的順序，"
                "可自行排定加工順序，調換欄位即可。<br><br>"
                "依檔名與載入的座標 CSV 比對排序；對不上會跳對話框說明。"
                "載入後才會出現「依序隱藏」按鈕（依加工順序播放）。")
            c3 = cell(
                "📐 上傳量測原始檔（可多選，.csv／.xlsx）",
                "台超量測產出的原始檔直接載入，可一次選多個檔"
                "（每檔一個分頁）。CSV 原始檔為 UTF-16／Tab 分隔，"
                "被 Excel 另存成 Big5／逗號或 .xlsx 也會自動辨識；"
                "載入後依矩形編號排序，載入失敗會跳出對話框說明原因。<br><br>"
                "分析頁含兩個子分頁：<b>量測中心座標分佈圖</b>（可旋轉、"
                "鎖定放大、超規標紅）與 <b>各項分佈圖</b>（勾選欄位，"
                "各欄用不同顏色畫在同一張圖）。")
            c4 = cell(
                "🟥 產生疊合圖（量測結果疊到座標檢視器）",
                "量測資料通常分成上下兩塊面板。孔陣列密集又對稱，"
                "電腦無法自動分辨正確對位（會有整排位移的歧義），"
                "所以要<b>用眼睛替每個面板各指定一個「錨點」</b>：<br>"
                "　① 在『量測中心座標分佈圖』點該面板一個矩形（角落最好）<br>"
                "　② 切到『合併顯示』點它對應的那個孔<br>"
                "　③ 按工具列「➕ 設面板錨點」<br>"
                "上下兩塊各做一次，都設好後「產生疊合圖」才會解鎖。<br><br>"
                "產生後依各面板錨點精準對齊（超規處紅點標示）；"
                "點量測矩形 ↔ 點合併顯示的孔，兩邊會互相鎖定對應，"
                "方便對照「矩形編號 ↔ 哪一區的哪個孔」。")
            c5 = cell(
                "📄 上傳 NC 檔（Operation 路徑）",
                "載入 LCH 加工 .nc 程式（可多選），Operation 依出現順序"
                "編為 1~4 並分色畫出加工路徑；灰虛線＝定位移動，"
                "StartJob→AbortJob 之間視為加工（微孔振鏡批次不在 NC 內）。"
                "<br><br>上方並顯示各 Operation 的加工段數與迴圈處數；"
                ".nc 同資料夾若有 Operation.csv，會自動帶出每處迴圈的"
                "實際重複次數（CutRepeat）。")
            c6 = cell(
                "📏 載入 DXF 檔＋補償檔（.CAL）",
                "DXF 圖形中心自動鎖定到第一象限 99×99、間距 1mm 方格的"
                "正中心；點任一方格，右側顯示該格是第幾個 X、第幾個 Y；"
                "按住 Shift 點另一格＝矩形範圍選取。<br><br>"
                "DXF 分頁內可再「📂 載入補償檔 (.CAL)」：點方格查看該點 "
                "X/Y 補償值（µm）、輸入增減量暫存（可範圍整體偏移），"
                "並匯出修改後的 .CAL；DXF 頁選好格位可一鍵"
                "「➡ 移至補償檔對應格位」。")
            for i, c in enumerate((c1, c2, c3, c4, c5, c6)):
                grid.addWidget(c, 1 + i // 3, i % 3,
                               QtCore.Qt.AlignTop)
            for col in range(3):
                grid.setColumnStretch(col, 1)
            grid.setRowStretch(2, 1)

            hint = QtWidgets.QScrollArea()
            hint.setWidgetResizable(True)
            hint.setFrameShape(QtWidgets.QFrame.NoFrame)
            hint.setWidget(inner)
            self.stack.addWidget(hint)   # 說明頁直接顯示，不佔分頁籤
            first = hint
        if first is not None:
            self._select(first)


def apply_dark(app):
    """套用深色主題：優先用 pyqtdarktheme，失敗則用內建深色 palette。"""
    try:
        import qdarktheme
        try:
            qdarktheme.setup_theme("dark")
        except Exception:  # noqa: BLE001
            app.setStyleSheet(qdarktheme.load_stylesheet("dark"))
        return
    except Exception:  # noqa: BLE001
        pass
    c = QtGui.QColor
    pal = QtGui.QPalette()
    pal.setColor(QtGui.QPalette.Window, c(31, 33, 37))
    pal.setColor(QtGui.QPalette.WindowText, c(220, 222, 224))
    pal.setColor(QtGui.QPalette.Base, c(26, 28, 31))
    pal.setColor(QtGui.QPalette.AlternateBase, c(40, 43, 47))
    pal.setColor(QtGui.QPalette.Text, c(220, 222, 224))
    pal.setColor(QtGui.QPalette.Button, c(48, 51, 56))
    pal.setColor(QtGui.QPalette.ButtonText, c(220, 222, 224))
    pal.setColor(QtGui.QPalette.ToolTipBase, c(40, 43, 47))
    pal.setColor(QtGui.QPalette.ToolTipText, c(220, 222, 224))
    pal.setColor(QtGui.QPalette.Highlight, c(74, 144, 217))
    pal.setColor(QtGui.QPalette.HighlightedText, c(255, 255, 255))
    pal.setColor(QtGui.QPalette.Disabled, QtGui.QPalette.Text, c(120, 120, 120))
    app.setStyle("Fusion")
    app.setPalette(pal)


def main():
    app = QtWidgets.QApplication(sys.argv)
    apply_dark(app)
    # 所有按鈕統一填色背景（與輸入框相近），大按鈕/分頁鈕有自己的樣式會覆蓋
    app.setStyleSheet(app.styleSheet() +
                      "QPushButton{background:#2a2e34;border:1px solid #454b54;"
                      "border-radius:6px;padding:5px 12px;}"
                      "QPushButton:hover{background:#343b44;}"
                      "QPushButton:pressed{background:#3c434d;}")
    font = app.font()
    font.setPointSize(max(font.pointSize(), 10))
    app.setFont(font)
    win = MainWindow()
    win.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()

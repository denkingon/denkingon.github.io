#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
切り抜き帳 — 真似したい・参考にしたい場面を、動画から切り抜いて貯める。

  python3 kirinuki.py scan VIDEO          ショットに分けて、切れ目・拍・色・一覧画像を出す
  python3 kirinuki.py cut  PICKS.json     picks.json の区間を切り抜き、見本帳 board.html を作る

要るもの: ffmpeg と ffprobe（mac なら `brew install ffmpeg`）。Python は標準ライブラリだけで動く。
Pillow があれば、ショットの一覧画像（AI に見せる用）も作る。

scan の出力（動画と同じ場所に <動画名>.kirinuki/ を作る）:
  index.html     切り抜き帳。ダブルクリックで開くと、動画と切れ目が読み込まれた状態で始まる
  data.js        scan の結果（index.html が読む）
  scan.json      同じものを JSON で
  frames/        ショットごとの 入り・中・出 のコマ
  sheet_sec_*.jpg   1秒1コマの一覧（時刻入り）
  sheet_shot_*.jpg  ショットごと 入り・中・出 の一覧（Pillow があるとき）

cut の出力（picks.json と同じ場所）:
  clips/NN_…mp4  切り抜き
  clips/NN_…jpg  フィルムの帯（6コマ）
  board.html     見本帳。切り抜きがループで並ぶ。解説（カット・カメラ・光・真似するなら）・タグ・元の時刻つき
  reel.mp4       まとめリール。題名カード＋切り抜きを1本につないだもの（スマホで通して見る用）
"""

import argparse
import array
import datetime
import html
import json
import math
import operator
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

VERSION = 1
HERE = os.path.dirname(os.path.abspath(__file__))

# ------------------------------------------------------------------ 共通

def die(msg):
    print("✗ " + msg, file=sys.stderr)
    sys.exit(1)


def say(msg):
    print(msg, file=sys.stderr, flush=True)


def need(tool):
    path = shutil.which(tool)
    if not path:
        die(f"{tool} が見つかりません。mac なら `brew install ffmpeg`、Windows なら https://ffmpeg.org から入れてください。")
    return path


def ffmpeg_major():
    try:
        out = subprocess.run([need("ffmpeg"), "-version"], capture_output=True, text=True).stdout
        m = re.search(r"ffmpeg version n?(\d+)", out)
        return int(m.group(1)) if m else 6
    except Exception:
        return 6


def passthrough_args():
    # ffmpeg 5.1 から -vsync は -fps_mode に変わった
    return ["-fps_mode", "passthrough"] if ffmpeg_major() >= 5 else ["-vsync", "0"]


def tc(t, frac=1):
    """秒 → 1:23.4"""
    if t is None:
        return ""
    sign = "-" if t < 0 else ""
    t = abs(t)
    m = int(t // 60)
    s = t - m * 60
    if frac:
        return f"{sign}{m}:{s:0{3 + frac}.{frac}f}"
    return f"{sign}{m}:{int(s):02d}"


def fname_safe(s, limit=40):
    s = re.sub(r'[\\/:*?"<>|\n\r\t]+', " ", s or "").strip()
    s = re.sub(r"\s+", "_", s)
    return s[:limit] or "clip"


def write_json(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def rel(path, start):
    try:
        return os.path.relpath(path, start).replace(os.sep, "/")
    except ValueError:  # Windows でドライブが違う
        return os.path.abspath(path).replace(os.sep, "/")


# ------------------------------------------------------------------ 動画を調べる

def probe(video):
    out = subprocess.run(
        [need("ffprobe"), "-v", "error", "-print_format", "json", "-show_format", "-show_streams", video],
        capture_output=True, text=True)
    if out.returncode != 0:
        die(f"ffprobe が読めませんでした: {video}\n{out.stderr.strip()}")
    d = json.loads(out.stdout)
    v = next((s for s in d["streams"] if s.get("codec_type") == "video"), None)
    if not v:
        die("映像のトラックがありません")
    a = next((s for s in d["streams"] if s.get("codec_type") == "audio"), None)

    def ratio(x):
        try:
            n, dd = x.split("/")
            return float(n) / float(dd) if float(dd) else 0.0
        except Exception:
            return 0.0

    fps = ratio(v.get("avg_frame_rate", "0/0")) or ratio(v.get("r_frame_rate", "0/0")) or 30.0
    w, h = int(v.get("width", 0)), int(v.get("height", 0))
    rot = 0
    for sd in v.get("side_data_list", []) or []:
        if "rotation" in sd:
            rot = int(sd["rotation"])
    if (v.get("tags") or {}).get("rotate"):
        rot = int(v["tags"]["rotate"])
    if abs(rot) in (90, 270):
        w, h = h, w
    sar = ratio(v.get("sample_aspect_ratio", "1:1").replace(":", "/")) or 1.0
    dur = float(d["format"].get("duration") or v.get("duration") or 0)
    start = float(d["format"].get("start_time") or 0)
    return {
        "file": os.path.basename(video),
        "duration": round(dur, 3),
        "start": start,
        "fps": round(fps, 4),
        "width": w,
        "height": h,
        "display_aspect": round(w * sar / h, 4) if h else 0,
        "has_audio": a is not None,
        "size": int(d["format"].get("size") or 0),
    }


def frame_times(video, start):
    """各フレームの表示時刻（秒・先頭0）。パケットの pts を並べ替える（デコードしないので速い）"""
    out = subprocess.run(
        [need("ffprobe"), "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time",
         "-of", "csv=p=0", video], capture_output=True, text=True)
    ts = []
    for line in out.stdout.split():
        line = line.strip().strip(",")
        if line and line != "N/A":
            try:
                ts.append(float(line))
            except ValueError:
                pass
    ts.sort()
    return [t - start for t in ts]


# ------------------------------------------------------------------ 切れ目を探す

SW, SH = 48, 27            # 判定用に縮めた大きさ
_Q4 = bytes(v >> 4 for v in range(256))   # 0..255 → 16 段


def frame_stats(video, nframes_hint=0):
    """縮小フレームを1枚ずつ読み、隣との差・色の平均を取る。標準ライブラリだけで回る"""
    fs = SW * SH * 3
    cmd = [need("ffmpeg"), "-v", "error", "-i", video, "-map", "0:v:0",
           "-vf", f"scale={SW}:{SH}:flags=area,format=rgb24", *passthrough_args(),
           "-f", "rawvideo", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    sub, mul = operator.sub, operator.mul
    prev_g = prev_h = prev_z = None
    prev_sd = 0.0
    stats = []        # (画素差, 色の分布差, 明るさ, r, g, b, 形の相関, 濃淡の幅)
    tiny = []         # 16x9 の濃淡（フラッシュ判定用）
    n = 0
    while True:
        b = p.stdout.read(fs)
        if not b or len(b) < fs:
            break
        r, g, bl = b[0::3], b[1::3], b[2::3]
        px = SW * SH
        mr, mg, mb = sum(r) / px, sum(g) / px, sum(bl) / px
        luma = 0.299 * mr + 0.587 * mg + 0.114 * mb
        h = []
        for ch in (r, g, bl):
            q = ch.translate(_Q4)
            h.extend(q.count(k) for k in range(16))
        if prev_g is not None:
            dpix = sum(map(abs, map(sub, g, prev_g))) / px
            dhist = sum(map(abs, map(sub, h, prev_h))) / (2 * 3 * px) * 100
        else:
            dpix = dhist = 0.0
        # 明るさと濃さをならした形（24x13）。照明が変わっても形が同じなら相関は高いまま
        z = [g[r0 + x] + g[r0 + x + 1] + g[r0 + SW + x] + g[r0 + SW + x + 1]
             for r0 in range(0, 26 * SW, 2 * SW) for x in range(0, SW - 1, 2)]
        m = sum(z) / len(z)
        z = [v - m for v in z]
        sd = math.sqrt(sum(map(mul, z, z)) / len(z)) / 4.0
        ncc = 0.0
        if prev_z is not None and sd > 0 and prev_sd > 0:
            ncc = sum(map(mul, z, prev_z)) / len(z) / (16.0 * sd * prev_sd)
        stats.append((dpix, dhist, luma, mr, mg, mb, ncc, min(sd, prev_sd)))
        tiny.append(bytes(g[y * SW + x] for y in range(1, SH, 3) for x in range(1, SW, 3)))
        prev_g, prev_h, prev_z, prev_sd = g, h, z, sd
        n += 1
        if nframes_hint and n % 500 == 0:
            say(f"  … {n}/{nframes_hint} コマ")
    p.wait()
    return stats, tiny


def detect_cuts(stats, tiny, fps, sens=1.0):
    """隣との差が、前後の“いつもの揺れ”より飛び抜けたところを切れ目とみなす。
    手持ち・ストロボの多い映像でも誤検出しにくいよう、閾値は周囲の中央値に比例させる"""
    N = len(stats)
    c = [0.5 * s[1] + 0.5 * s[0] for s in stats]
    hard = 12.0 / sens
    cuts = []
    for i in range(1, N):
        lo, hi = max(1, i - 6), min(N, i + 7)
        nb = sorted(c[j] for j in range(lo, hi) if abs(j - i) > 1)
        base = nb[len(nb) // 2] if nb else 0.0
        if c[i] >= hard and c[i] >= (3.0 * base + 4.0) / sens and c[i] == max(c[max(1, i - 2):i + 3]):
            # 雷・ストロボ・照明の切り替え: 色は大きく変わるが、形は前のコマのまま → 切れ目ではない
            if stats[i][6] > 0.75 and stats[i][7] >= 6:
                continue
            cuts.append(i)

    # フラッシュ（白飛び1〜3コマ）は切れ目ではない: 前後が同じ絵に戻っていれば捨てる
    def tdiff(a, b):
        return sum(map(abs, map(operator.sub, tiny[a], tiny[b]))) / len(tiny[a])

    keep, skip = [], set()
    for k, i in enumerate(cuts):
        if i in skip:
            continue
        j = next((x for x in cuts[k + 1:k + 3] if x - i <= 3), None)
        if j is not None and tdiff(i - 1, j) < 12:
            skip.add(j)
            continue
        keep.append(i)
    # 2コマ未満の切れ端は前のショットに含める
    out = []
    for i in keep:
        if out and i - out[-1] < 2:
            continue
        out.append(i)
    return out, c


# ------------------------------------------------------------------ 音と拍

def audio_analysis(video, info):
    """音の立ち上がり（5帯域）からテンポと拍の格子を推定する。
    拍が一つに決まらない曲（はね・変拍子・テンポの揺れ）は「推定できない」と正直に返す。
    映像の切れ目が拍に揃っているかを見るためのもので、外れることはある"""
    if not info["has_audio"]:
        return None
    sr, hop = 11025, 110                    # 約 100 コマ/秒
    fr = sr / hop
    bands = [(0, 120), (120, 300), (300, 800), (800, 2000), (2000, 5000)]
    nb = len(bands)
    fc = "[0:a:0]aresample=%d,aformat=channel_layouts=mono,asplit=%d%s;" % (
        sr, nb, "".join(f"[i{k}]" for k in range(nb)))
    for k, (lo, hi) in enumerate(bands):
        f = []
        if lo:
            f.append(f"highpass=f={lo},highpass=f={lo}")
        if hi:
            f.append(f"lowpass=f={hi},lowpass=f={hi}")
        fc += f"[i{k}]{','.join(f)}[b{k}];"
    fc += "".join(f"[b{k}]" for k in range(nb)) + f"amerge=inputs={nb}[o]"
    p = subprocess.run([need("ffmpeg"), "-v", "error", "-i", video, "-filter_complex", fc, "-map", "[o]",
                        "-f", "s16le", "-acodec", "pcm_s16le", "-"], capture_output=True)
    if p.returncode != 0 or not p.stdout:
        say("  音が読めませんでした（拍は出しません）")
        return None
    a = array.array("h")
    a.frombytes(p.stdout[: len(p.stdout) // (2 * nb) * (2 * nb)])
    if sys.byteorder == "big":
        a.byteswap()
    N = len(a) // (hop * nb)
    if N < 500:
        return None
    mul = operator.mul
    E = []
    for b in range(nb):
        ch = a[b::nb]
        E.append([sum(map(mul, ch[k * hop:(k + 1) * hop], ch[k * hop:(k + 1) * hop])) / hop for k in range(N)])
    # 表示用の音量（dB, 20Hz）
    tot = [sum(E[b][k] for b in range(nb)) for k in range(N)]
    st = int(round(fr / 20))
    env = [round(10 * math.log10(sum(tot[k:k + st]) / st / (32768.0 ** 2) + 1e-10), 1)
           for k in range(0, N - st + 1, st)]
    # 立ち上がりの強さ
    flux = [0.0] * N
    for b in range(nb):
        mx = max(E[b]) or 1.0
        L = [math.log1p(1000.0 * e / mx) for e in E[b]]
        for k in range(1, N):
            d = L[k] - L[k - 1]
            if d > 0:
                flux[k] += d
    w = 50
    cs = [0.0]
    for v in flux:
        cs.append(cs[-1] + v)
    on = []
    for k in range(N):
        lo, hi = max(0, k - w), min(N, k + w + 1)
        on.append(flux[k] - (cs[hi] - cs[lo]) / (hi - lo))

    # テンポの候補（自己相関の山）
    ac = {}
    for L in range(int(fr * 60 / 220), int(fr * 60 / 50) + 2):
        ac[L] = sum(map(mul, on[:N - L], on[L:])) / (N - L)
    peaks = sorted(((ac[L], L) for L in ac if L - 1 in ac and L + 1 in ac and ac[L] >= ac[L - 1] and ac[L] >= ac[L + 1]),
                   reverse=True)
    if not peaks:
        return None
    top_v, top_L = peaks[0]

    def related(L1, L2):
        r = max(L1, L2) / min(L1, L2)
        return any(abs(r - q) / q < 0.04 for q in (1, 2, 3, 4, 1.5))

    rivals = [(v, L) for v, L in peaks[1:6] if not related(L, top_L)]
    ambiguous = bool(rivals) and rivals[0][0] >= 0.9 * top_v
    bpm0 = 60 * fr / top_L
    while bpm0 < 70:
        bpm0 *= 2
    while bpm0 > 180:
        bpm0 /= 2

    result = {"env_hz": round(fr / st, 3), "env": env}
    if ambiguous:
        result.update({"bpm": None, "confidence": "low", "beats": [],
                       "candidates": [round(60 * fr / L, 1) for _, L in peaks[:4]]})
        return result

    # 一定テンポの格子を合わせる（強い立ち上がりだけで、テンポを ±2% の範囲で細かく探す）
    srt = sorted(on, reverse=True)
    th = srt[int(N * 0.08)]
    pts = [(k / fr, on[k]) for k in range(N) if on[k] > th]
    best = (0.0, bpm0, 0.0)
    b = bpm0 * 0.98
    while b <= bpm0 * 1.02:
        P = 60.0 / b
        cx = sy = tw = 0.0
        for t, wv in pts:
            ang = 2 * math.pi * (t % P) / P
            cx += wv * math.cos(ang)
            sy += wv * math.sin(ang)
            tw += wv
        R = math.hypot(cx, sy) / tw
        if R > best[0]:
            best = (R, b, (math.atan2(sy, cx) / (2 * math.pi) % 1.0) * P)
        b += 0.02
    R, bpm, phi = best
    P = 60.0 / bpm
    # 音のある範囲だけ拍を置く
    loud = [k for k in range(len(env)) if env[k] > max(env) - 30]
    t_first = loud[0] / (fr / st) if loud else 0
    t_last = loud[-1] / (fr / st) if loud else N / fr
    k0 = math.ceil((t_first - phi) / P)
    beats = []
    t = phi + k0 * P
    while t <= t_last:
        beats.append(round(t, 3))
        t += P
    result.update({"bpm": round(bpm, 2), "period": round(P, 5), "phase": round(phi, 4),
                   "grid_strength": round(R, 3), "confidence": "ok", "beats": beats})
    return result


def cut_alignment(shots, audio, fps):
    """切れ目が拍に揃っているか。拍の格子に対する位相が一か所に固まっていれば“揃っている”。
    格子と知覚の拍の間の一定のずれは許す（固まり方だけを見る）"""
    if not audio or not audio.get("beats"):
        return None
    P, phi = audio["period"], audio["phase"]
    ph = [((s["in"] - phi) % P) / P for s in shots[1:]]
    if len(ph) < 8:
        return None
    cx = sum(math.cos(2 * math.pi * x) for x in ph) / len(ph)
    sy = sum(math.sin(2 * math.pi * x) for x in ph) / len(ph)
    R = math.hypot(cx, sy)
    mu = math.atan2(sy, cx) / (2 * math.pi) % 1.0       # 切れ目の固まる位相
    tol = max(1.5 / fps, 0.08 * P) / P
    for s, x in zip(shots[1:], ph):
        d = (x - mu + 0.5) % 1.0 - 0.5
        dh = (x - mu) % 0.5
        dh = min(dh, 0.5 - dh)
        s["beat"] = {"phase": round(x, 3), "kind": "on" if abs(d) <= tol else ("half" if dh <= tol else "off")}
    on = sum(1 for s in shots[1:] if s["beat"]["kind"] == "on") / len(ph)
    half = sum(1 for s in shots[1:] if s["beat"]["kind"] == "half") / len(ph)
    off_ms = ((mu + 0.5) % 1.0 - 0.5) * P * 1000
    level = "strong" if R >= 0.35 else ("partial" if R >= 0.15 else "none")
    return {"R": round(R, 3), "on": round(on, 2), "half": round(half, 2), "offset_ms": round(off_ms),
            "level": level}


# ------------------------------------------------------------------ コマを抜き出す

def grab_frames(video, targets, outdir, width=320):
    """targets: [(名前, 秒)] → outdir/名前.jpg。1枚ずつ素早く頭出しして抜く（並列）"""
    os.makedirs(outdir, exist_ok=True)

    def run(tgt):
        name, t = tgt
        subprocess.run([need("ffmpeg"), "-v", "error", "-y", "-ss", f"{max(0.0, t):.4f}", "-i", video,
                        "-frames:v", "1", "-vf", f"scale={width}:-2", "-q:v", "4",
                        os.path.join(outdir, name + ".jpg")], capture_output=True)

    with ThreadPoolExecutor(max_workers=max(2, min(8, os.cpu_count() or 4))) as ex:
        list(ex.map(run, targets))


def sec_sheets(video, outdir, info):
    """1秒1コマの一覧（時刻入り）。drawtext が無い ffmpeg では時刻なしで作る"""
    cols, rows = 10, 8
    tw = 200
    base = f"fps=1,scale={tw}:-2"
    label = "drawtext=text='%{pts\\:hms}':x=3:y=3:fontsize=14:fontcolor=yellow:box=1:boxcolor=black@0.6"
    tile = f"tile={cols}x{rows}:padding=2:color=black"
    for vf in (f"{base},{label},{tile}", f"{base},{tile}"):
        for old in [f for f in os.listdir(outdir) if f.startswith("sheet_sec_")]:
            os.remove(os.path.join(outdir, old))
        r = subprocess.run([need("ffmpeg"), "-v", "error", "-y", "-i", video, "-vf", vf, "-an", "-q:v", "4",
                            os.path.join(outdir, "sheet_sec_%02d.jpg")], capture_output=True, text=True)
        if r.returncode == 0:
            return sorted(f for f in os.listdir(outdir) if f.startswith("sheet_sec_"))
    return []


def shot_sheets(outdir, shots, per=24):
    """ショットごとに 入り・中・出 を横に並べた一覧（Pillow があるとき）"""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:
        return []
    try:
        font = ImageFont.load_default(size=15)
    except TypeError:
        font = ImageFont.load_default()
    names = []
    tw = 200
    for page in range(0, len(shots), per):
        group = shots[page:page + per]
        ims = []
        for s in group:
            row = []
            for p in s["frames"]:
                try:
                    im = Image.open(os.path.join(outdir, p)).convert("RGB")
                    im = im.resize((tw, int(im.height * tw / im.width)))
                except Exception:
                    im = Image.new("RGB", (tw, int(tw * 9 / 16)), (40, 40, 40))
                row.append(im)
            ims.append(row)
        th = max(r[0].height for r in ims)
        cw = tw * 3 + 8
        ncol = 2
        nrow = math.ceil(len(group) / ncol)
        sheet = Image.new("RGB", (ncol * cw + (ncol - 1) * 12, nrow * (th + 22)), (12, 12, 12))
        d = ImageDraw.Draw(sheet)
        for k, (s, row) in enumerate(zip(group, ims)):
            x0 = (k % ncol) * (cw + 12)
            y0 = (k // ncol) * (th + 22)
            for j, im in enumerate(row):
                sheet.paste(im, (x0 + j * (tw + 4), y0 + 20))
            lab = f"#{s['n']}  {tc(s['in'])} - {tc(s['out'])}  ({s['dur']:.2f}s)  motion {s['motion']}"
            if s.get("beat") and s["beat"]["kind"] == "on":
                lab += "  [on beat]"
            d.text((x0 + 2, y0 + 2), lab, fill=(255, 220, 80), font=font)
        name = f"sheet_shot_{page // per + 1:02d}.jpg"
        sheet.save(os.path.join(outdir, name), quality=82)
        names.append(name)
    return names


# ------------------------------------------------------------------ scan

def default_outdir(video):
    stem = os.path.splitext(os.path.basename(video))[0]
    return os.path.join(os.path.dirname(os.path.abspath(video)), stem + ".kirinuki")


def cmd_scan(args):
    video = os.path.abspath(args.video)
    if not os.path.exists(video):
        die(f"動画がありません: {video}")
    out = os.path.abspath(args.out or default_outdir(video))
    os.makedirs(out, exist_ok=True)
    info = probe(video)
    say(f"■ {info['file']}  {tc(info['duration'])}  {info['width']}x{info['height']}  {info['fps']}fps")

    say("・コマの差を読んでいる")
    times = frame_times(video, info["start"])
    stats, tiny = frame_stats(video, nframes_hint=len(times))
    N = len(stats)
    if len(times) != N:            # パケットとフレームの数が合わなければ等間隔とみなす
        times = [i / info["fps"] for i in range(N)]
    cuts, curve = detect_cuts(stats, tiny, info["fps"], args.sens)
    info["frames"] = N

    say("・音から拍を推定している")
    audio = None if args.no_audio else audio_analysis(video, info)

    bounds = [0] + cuts + [N]
    shots = []
    for k in range(len(bounds) - 1):
        f0, f1 = bounds[k], bounds[k + 1] - 1
        t_in = times[f0]
        t_out = times[f1 + 1] if f1 + 1 < N else info["duration"]
        seg = stats[f0 + 1:f1 + 1] or stats[f0:f0 + 1]
        motion = sum(s[0] for s in seg) / len(seg)
        allseg = stats[f0:f1 + 1]
        r = sum(s[3] for s in allseg) / len(allseg)
        g = sum(s[4] for s in allseg) / len(allseg)
        b = sum(s[5] for s in allseg) / len(allseg)
        luma = sum(s[2] for s in allseg) / len(allseg)
        shot = {
            "n": k + 1, "in": round(t_in, 3), "out": round(t_out, 3), "dur": round(t_out - t_in, 3),
            "f0": f0, "f1": f1, "motion": round(motion, 1), "luma": round(luma),
            "color": "#%02x%02x%02x" % (int(r), int(g), int(b)),
        }
        if audio and audio.get("period"):
            shot["beats"] = round(shot["dur"] / audio["period"], 2)
        shots.append(shot)
    align = cut_alignment(shots, audio, info["fps"])

    # 入り・中・出 のコマ
    say(f"・{len(shots)} ショットのコマを抜いている")
    targets = []
    half = 0.5 / info["fps"]
    for s in shots:
        f0, f1 = s["f0"], s["f1"]
        picks = [min(f1, f0 + 1), (f0 + f1) // 2, max(f0, f1 - 1)]
        s["frames"] = []
        for tag, f in zip("abc", picks):
            name = f"s{s['n']:04d}{tag}"
            targets.append((name, times[f] - half * 0.5))   # そのコマの少し手前に頭出し
            s["frames"].append(f"frames/{name}.jpg")
    if os.path.isdir(os.path.join(out, "frames")):
        shutil.rmtree(os.path.join(out, "frames"))
    grab_frames(video, targets, os.path.join(out, "frames"), width=args.thumb)

    say("・一覧画像を作っている")
    sheets = sec_sheets(video, out, info)
    ssheets = shot_sheets(out, shots)

    durs = sorted(s["dur"] for s in shots)
    summary = {
        "shots": len(shots),
        "median_shot": round(durs[len(durs) // 2], 2) if durs else 0,
        "shortest": round(durs[0], 3) if durs else 0,
        "longest": round(durs[-1], 2) if durs else 0,
    }
    if audio:
        summary["bpm"] = audio.get("bpm")
        if align:
            summary["cut_beat"] = align

    info_out = dict(info)
    info_out.pop("start", None)
    scan = {
        "kirinuki": VERSION, "kind": "scan",
        "made": datetime.datetime.now().isoformat(timespec="seconds"),
        "video": dict(info_out, path=rel(video, out)),
        "params": {"sens": args.sens},
        "summary": summary,
        "shots": shots,
        "audio": audio,
        "sheets": {"sec": sheets, "shot": ssheets},
    }
    write_json(os.path.join(out, "scan.json"), scan)
    picks_path = os.path.join(out, "picks.json")
    picks = None
    if os.path.exists(picks_path):
        try:
            with open(picks_path, encoding="utf-8") as f:
                picks = json.load(f)
        except Exception:
            picks = None
    write_data_js(out, scan, picks)
    tool = os.path.join(HERE, "index.html")
    if os.path.exists(tool):
        shutil.copyfile(tool, os.path.join(out, "index.html"))
    say("")
    say(f"✓ {out}")
    line = f"  ショット {summary['shots']}  中央 {summary['median_shot']}秒"
    if audio and audio.get("bpm"):
        line += f"  推定 {audio['bpm']:.1f} bpm"
        if align:
            line += {"strong": "・切れ目は拍に揃っている", "partial": "・切れ目はところどころ拍に揃う",
                     "none": "・切れ目は拍と無関係"}[align["level"]] + f"（R={align['R']}）"
    elif audio:
        line += "  拍は一つに決まらない曲（拍の表示なし）"
    say(line)
    if os.path.exists(tool):
        say(f"  開く: {os.path.join(out, 'index.html')}")
    else:
        say("  切り抜き帳: https://denkingon.github.io/kirinuki/ に動画と scan.json を入れる")


def write_data_js(out, scan, picks):
    """index.html が file:// でも読めるよう、JSON を <script> で読める形にして置く"""
    with open(os.path.join(out, "data.js"), "w", encoding="utf-8") as f:
        f.write("/* kirinuki.py が書いた。index.html が読む */\n")
        f.write("window.KIRINUKI_SCAN = ")
        json.dump(scan, f, ensure_ascii=False)
        f.write(";\nwindow.KIRINUKI_PICKS = ")
        json.dump(picks, f, ensure_ascii=False)
        f.write(";\n")


# ------------------------------------------------------------------ cut

# 切り抜きごとの解説の欄（picks.json のキー → 見出し）。どれも省略してよい
FIELDS = [
    ("note", "何が起きているか"),
    ("cut", "カット・編集"),
    ("camera", "カメラ"),
    ("light", "光・色"),
    ("how", "真似するなら"),
]


def find_video(picks, picks_path, given):
    if given:
        return os.path.abspath(given)
    base = os.path.dirname(os.path.abspath(picks_path))
    v = picks.get("video") or {}
    cands = []
    if v.get("path"):
        cands.append(os.path.join(base, v["path"]))
    if v.get("file"):
        cands += [os.path.join(base, v["file"]), os.path.join(os.path.dirname(base), v["file"])]
    for c in cands:
        if os.path.exists(c):
            return os.path.abspath(c)
    die("元の動画が見つかりません。--video で場所を教えてください")


def clip_stem(k, p):
    return f"{k:02d}_{tc(float(p['in']), 0).replace(':', 'm')}s_{fname_safe(p.get('title'))}"


def cmd_cut(args):
    picks_path = os.path.abspath(args.picks)
    with open(picks_path, encoding="utf-8") as f:
        picks = json.load(f)
    items = picks.get("picks") or []
    if not items:
        die("picks が空です")
    video = find_video(picks, picks_path, args.video)
    info = probe(video)
    out = os.path.abspath(args.out or os.path.dirname(picks_path))
    cdir = os.path.join(out, "clips")
    os.makedirs(cdir, exist_ok=True)
    say(f"■ {info['file']} から {len(items)} 箇所を切り抜く")

    def one(arg):
        k, p = arg
        t0 = max(0.0, float(p["in"]) - args.pad)
        t1 = min(info["duration"], float(p["out"]) + args.pad)
        dur = max(0.1, t1 - t0)
        # in/out はショットの「最初のフレームの時刻」。半フレーム手前から読み始めて in のフレームを確実に入れ、
        # 長さは（ffmpeg が最初のフレームから数えるので）半フレーム短くして、out のフレーム＝次のショットの頭を入れない
        half = 0.5 / (info["fps"] or 30)
        ss = max(0.0, t0 - half)
        stem = clip_stem(k, p)
        mp4 = os.path.join(cdir, stem + ".mp4")
        cmd = [need("ffmpeg"), "-v", "error", "-y", "-ss", f"{ss:.4f}", "-i", video, "-t", f"{dur - half:.4f}",
               "-map", "0:v:0", "-c:v", "libx264", "-preset", "medium", "-crf", str(args.crf),
               "-pix_fmt", "yuv420p", "-movflags", "+faststart"]
        if args.height:
            cmd += ["-vf", f"scale=-2:{args.height}"]
        if args.mute or not info["has_audio"]:
            cmd += ["-an"]
        else:
            cmd += ["-map", "0:a:0?", "-c:a", "aac", "-b:a", "160k"]
        cmd.append(mp4)
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            say(f"  ✗ {stem}: {r.stderr.strip()[-300:]}")
            return None
        strip = os.path.join(cdir, stem + ".jpg")
        n = 6
        subprocess.run([need("ffmpeg"), "-v", "error", "-y", "-i", mp4, "-vf",
                        f"fps={n}/{dur:.3f},scale=240:-2,tile={n}x1:padding=2:color=black", "-frames:v", "1",
                        "-q:v", "4", strip], capture_output=True)
        # 見本帳で再生前に出す静止画（クリップの真ん中のフレーム）
        poster = os.path.join(cdir, stem + ".poster.jpg")
        subprocess.run([need("ffmpeg"), "-v", "error", "-y", "-ss", f"{dur * 0.5:.3f}", "-i", mp4,
                        "-vf", "scale='min(960,iw)':-2", "-frames:v", "1", "-q:v", "4", poster], capture_output=True)
        say(f"  ✓ {k:02d} {tc(t0)}–{tc(t1)}  {p.get('title', '')}")
        return {"file": rel(mp4, out), "strip": rel(strip, out) if os.path.exists(strip) else None,
                "poster": rel(poster, out) if os.path.exists(poster) else None,
                "t0": round(t0, 3), "t1": round(t1, 3)}

    with ThreadPoolExecutor(max_workers=max(2, min(4, os.cpu_count() or 2))) as ex:
        results = list(ex.map(one, enumerate(items, 1)))
    for p, r in zip(items, results):
        if r:
            p["clip"] = r
    picks.setdefault("video", {})
    picks["video"].update({"file": info["file"], "duration": info["duration"], "fps": info["fps"],
                           "width": info["width"], "height": info["height"], "path": rel(video, out)})

    reel_rel = None
    if not args.no_reel:
        say("・まとめリールを作っている")
        reel = os.path.join(out, "reel.mp4")
        if make_reel(reel, picks, out, info, args):
            reel_rel = rel(reel, out)
            say(f"  ✓ {reel}")
    picks["reel"] = reel_rel
    write_json(os.path.join(out, "picks.json"), picks)
    board = os.path.join(out, args.board)
    write_board(board, picks, out)
    # scan の結果が同じ場所にあれば、切り抜き帳（index.html）でも今の picks が開くように data.js を書き直す
    scan_path = os.path.join(out, "scan.json")
    if os.path.exists(scan_path):
        try:
            with open(scan_path, encoding="utf-8") as f:
                write_data_js(out, json.load(f), picks)
            tool = os.path.join(HERE, "index.html")
            if os.path.exists(tool):
                shutil.copyfile(tool, os.path.join(out, "index.html"))
        except (OSError, ValueError) as e:
            say(f"  （data.js は更新できなかった: {e}）")
    say(f"\n✓ 見本帳: {board}")


# ------------------------------------------------------------------ まとめリール

def find_font(given=None):
    """日本語の出る太めの書体を探す（mac / Windows / Linux）"""
    if given:
        return given if os.path.exists(given) else None
    cands = [
        "/System/Library/Fonts/ヒラギノ角ゴシック W6.ttc",
        "/System/Library/Fonts/ヒラギノ角ゴシック W5.ttc",
        "/System/Library/Fonts/ヒラギノ角ゴシック W3.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/Library/Fonts/Arial Unicode.ttf",
        "C:/Windows/Fonts/YuGothB.ttc", "C:/Windows/Fonts/meiryob.ttc", "C:/Windows/Fonts/meiryo.ttc",
        "C:/Windows/Fonts/msgothic.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/opentype/ipafont-gothic/ipag.ttf",
        "/usr/share/fonts/truetype/fonts-japanese-gothic.ttf",
    ]
    for c in cands:
        if os.path.exists(c):
            return c
    if shutil.which("fc-match"):
        r = subprocess.run(["fc-match", "-f", "%{file}", ":lang=ja:weight=bold"], capture_output=True, text=True)
        if r.returncode == 0 and r.stdout and os.path.exists(r.stdout):
            return r.stdout
    return None


def make_reel(reel, picks, out, info, args):
    """切り抜きを1本につなぐ。各切り抜きの前に 2 秒の題名カード、切り抜きの左下に番号と題名。
    スマホでそのまま見る用。書体が見つからない・drawtext の無い ffmpeg では文字なしでつなぐ"""
    items = [(k, p) for k, p in enumerate(picks.get("picks", []), 1) if p.get("clip")]
    if not items:
        return False
    H = 720
    W = int(round(info["width"] * H / info["height"] / 2)) * 2 if info["height"] else 1280
    fps = "30000/1001" if abs(info["fps"] - 29.97) < 0.05 else ("24000/1001" if abs(info["fps"] - 23.976) < 0.05
                                                                  else str(round(info["fps"]) or 30))
    font = find_font(args.font)
    tmp = tempfile.mkdtemp(prefix="kirinuki_reel_")
    try:
        if font:
            ext = os.path.splitext(font)[1]
            try:
                os.symlink(font, os.path.join(tmp, "font" + ext))
            except Exception:
                shutil.copyfile(font, os.path.join(tmp, "font" + ext))
            fontarg = "fontfile=font" + ext
        parts = []
        total = len(items)
        fs_big, fs_mid, fs_small = max(28, W // 24), max(20, W // 42), max(16, W // 52)
        has_audio = info["has_audio"] and not args.mute

        def run(cmd):
            return subprocess.run(cmd, cwd=tmp, capture_output=True, text=True)

        for idx, (k, p) in enumerate(items):
            a, b = float(p["in"]), float(p["out"])
            with open(os.path.join(tmp, f"n{idx}.txt"), "w", encoding="utf-8") as f:
                f.write(f"{k:02d} / {total:02d}")
            with open(os.path.join(tmp, f"t{idx}.txt"), "w", encoding="utf-8") as f:
                f.write(p.get("title", ""))
            with open(os.path.join(tmp, f"m{idx}.txt"), "w", encoding="utf-8") as f:
                f.write(f"{tc(a)} – {tc(b)}   {b - a:.1f}秒   " + " ".join(p.get("tags", [])))
            with open(os.path.join(tmp, f"l{idx}.txt"), "w", encoding="utf-8") as f:
                f.write(f"{k:02d}  {p.get('title', '')}")
            card, body = f"c{idx}.mp4", f"b{idx}.mp4"
            aud = ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
            if font:
                vf = (f"drawtext={fontarg}:textfile=n{idx}.txt:expansion=none:fontcolor=0xd2412f:fontsize={fs_mid}:x=(w-text_w)/2:y=h*0.30,"
                      f"drawtext={fontarg}:textfile=t{idx}.txt:expansion=none:fontcolor=white:fontsize={fs_big}:x=(w-text_w)/2:y=h*0.42,"
                      f"drawtext={fontarg}:textfile=m{idx}.txt:expansion=none:fontcolor=0x8d949a:fontsize={fs_small}:x=(w-text_w)/2:y=h*0.58")
            else:
                vf = "null"
            r = run([need("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=0x141516:s={W}x{H}:r={fps}:d=2",
                     *aud, "-vf", vf, "-shortest", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                     "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2", "-t", "2", card])
            if r.returncode != 0 and font:          # drawtext が無い ffmpeg
                font = None
                r = run([need("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=0x141516:s={W}x{H}:r={fps}:d=2",
                         *aud, "-shortest", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2", "-t", "2", card])
            if r.returncode != 0:
                say("  リールの題名カードが作れませんでした: " + r.stderr.strip()[-200:])
                return False
            src = os.path.join(out, p["clip"]["file"])
            vf = f"scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps}"
            if font:
                vf += (f",drawtext={fontarg}:textfile=l{idx}.txt:expansion=none:fontcolor=white:fontsize={fs_small}:"
                       f"x={fs_small}:y=h-{fs_small * 2}:box=1:boxcolor=black@0.55:boxborderw={fs_small // 3}")
            cmd = [need("ffmpeg"), "-v", "error", "-y", "-i", src]
            if has_audio:
                cmd += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                        "-filter_complex", f"[0:v]{vf}[v];[0:a][1:a]amix=inputs=2:duration=first:normalize=0[a]",
                        "-map", "[v]", "-map", "[a]"]
            else:
                cmd += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-vf", vf, "-map", "0:v", "-map", "1:a",
                        "-shortest"]
            cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2", body]
            r = run(cmd)
            if r.returncode != 0 and has_audio:       # 切り抜きに音が無いとき
                r = run([need("ffmpeg"), "-v", "error", "-y", "-i", src, "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                         "-vf", vf, "-map", "0:v", "-map", "1:a", "-shortest", "-c:v", "libx264", "-preset", "veryfast",
                         "-crf", "20", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2", body])
            if r.returncode != 0:
                say("  リールの切り抜きが作れませんでした: " + r.stderr.strip()[-200:])
                return False
            parts += [card, body]
        with open(os.path.join(tmp, "list.txt"), "w", encoding="utf-8") as f:
            for x in parts:
                f.write(f"file '{x}'\n")
        r = run([need("ffmpeg"), "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", "list.txt",
                 "-c", "copy", "-movflags", "+faststart", "reel.mp4"])
        if r.returncode != 0:
            say("  リールをつなげませんでした: " + r.stderr.strip()[-200:])
            return False
        shutil.move(os.path.join(tmp, "reel.mp4"), reel)
        if not font:
            say("  （日本語の書体が見つからないか、ffmpeg に drawtext が無いので、文字なしで作りました。--font で書体を指定できます）")
        return True
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------------ 見本帳

BOARD_CSS = """
:root{--bg:#141516;--card:#1d1f21;--line:#2c2f33;--text:#d9dde0;--soft:#8d949a;--faint:#5d6368;--red:#d2412f;
 --ui:"Hiragino Kaku Gothic ProN","Hiragino Sans","Yu Gothic UI","Yu Gothic","Noto Sans JP",system-ui,sans-serif;
 --mono:ui-monospace,"SF Mono",Menlo,Consolas,monospace}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.7 var(--ui);-webkit-font-smoothing:antialiased;word-break:auto-phrase}
header{position:sticky;top:0;z-index:5;background:rgba(20,21,22,.95);backdrop-filter:blur(6px);border-bottom:1px solid var(--line);padding:14px 22px 10px}
h1{margin:0;font-size:17px;font-weight:700;letter-spacing:.02em}
.src{color:var(--soft);font-size:12px;margin-top:2px;word-break:break-all;display:flex;gap:4px 14px;flex-wrap:wrap}
.src a{color:var(--text)}
.tags{display:flex;flex-wrap:wrap;gap:6px;margin-top:10px}
.tag{border:1px solid var(--line);background:none;color:var(--soft);border-radius:999px;padding:2px 10px;font:12px var(--ui);cursor:pointer}
.tag[aria-pressed=true]{border-color:var(--text);color:var(--text)}
.tl{position:relative;height:30px;margin-top:10px;background:#0c0d0e;border:1px solid var(--line);border-radius:3px;overflow:hidden;cursor:pointer}
.tl .cs{position:absolute;top:0;bottom:0}
.tl .pk{position:absolute;top:0;bottom:0;border-left:2px solid var(--red);border-right:2px solid var(--red);background:rgba(210,65,47,.22)}
.tl .pk span{position:absolute;left:3px;top:1px;font:10px var(--mono);color:#fff;text-shadow:0 0 3px #000}
.ovw{max-width:1800px;margin:0 auto;padding:18px 22px 0}
.ovw details{background:var(--card);border:1px solid var(--line);border-radius:6px;padding:12px 18px}
.ovw summary{cursor:pointer;font-weight:700;font-size:14px}
.ovw .txt{margin-top:8px;font-size:13.5px;line-height:1.9;color:#c4c9cd;max-width:70em}
.ovw .txt p{margin:0 0 .7em}
.ovw .txt b{color:var(--text)}
main{padding:20px 22px 80px;display:grid;grid-template-columns:repeat(auto-fill,minmax(440px,1fr));gap:22px;max-width:1800px;margin:0 auto}
.card{background:var(--card);border:1px solid var(--line);border-radius:6px;overflow:hidden;display:flex;flex-direction:column}
.card.hide{display:none}
.vw{position:relative;background:#000}
.vw video{display:block;width:100%;aspect-ratio:var(--ar,16/9);background:#000;object-fit:contain}
.vw .snd{position:absolute;right:8px;bottom:8px;border:0;border-radius:4px;background:rgba(0,0,0,.6);color:#fff;font:12px var(--ui);padding:4px 9px;cursor:pointer}
.strip{display:block;width:100%;border-top:1px solid #000;opacity:.9}
.body{padding:12px 16px 16px;display:flex;flex-direction:column;gap:9px}
.head{display:flex;gap:10px;align-items:baseline}
.no{font:700 12px var(--mono);color:var(--red)}
.title{font-size:15.5px;font-weight:700;line-height:1.5;margin:0}
.meta{font:12px var(--mono);color:var(--soft);display:flex;flex-wrap:wrap;gap:4px 14px}
.meta a{color:var(--soft)}
.ctags{display:flex;flex-wrap:wrap;gap:5px}
.ctags span{font-size:11px;color:var(--soft);border:1px solid var(--line);border-radius:3px;padding:0 6px}
.fld{display:grid;grid-template-columns:7.4em 1fr;gap:10px;font-size:13.2px;line-height:1.85;color:#c4c9cd}
.fld>h3{margin:0;font-size:11.5px;font-weight:700;color:var(--soft);padding-top:.2em;letter-spacing:.02em}
.fld>div p{margin:0 0 .45em}
.fld>div p:last-child{margin:0}
.fld b{color:var(--text)}
.fld.how{border-top:1px solid var(--line);padding-top:9px}
.fld.how>h3{color:var(--red)}
.ov{position:fixed;inset:0;z-index:20;background:rgba(0,0,0,.88);display:none;align-items:center;justify-content:center;flex-direction:column;gap:10px}
.ov.on{display:flex}
.ov video{max-width:92vw;max-height:78vh;background:#000}
.ov .bar{color:var(--soft);font:12px var(--mono);display:flex;gap:14px;align-items:center}
.ov button{background:#2a2d31;color:var(--text);border:1px solid var(--line);border-radius:4px;padding:4px 12px;font:12px var(--ui);cursor:pointer}
footer{color:var(--faint);font-size:11px;text-align:center;padding:30px}
@media (max-width:520px){main{grid-template-columns:1fr;padding:14px}.fld{grid-template-columns:1fr;gap:2px}}
"""

BOARD_JS = r"""
(function(){
const D = window.BOARD; const cards=[...document.querySelectorAll('.card')];
// 見えているものだけ再生（重くしない）
const io=new IntersectionObserver(es=>{for(const e of es){const v=e.target; if(e.isIntersecting){v.play().catch(()=>{})}else{v.pause()}}},{threshold:.35});
document.querySelectorAll('.card video').forEach(v=>io.observe(v));
document.querySelectorAll('.snd').forEach(b=>b.onclick=()=>{const v=b.closest('.vw').querySelector('video');
  const on=v.muted; document.querySelectorAll('.card video').forEach(x=>{x.muted=true}); document.querySelectorAll('.snd').forEach(x=>x.textContent='音を出す');
  if(on){v.muted=false;v.currentTime=0;v.play();b.textContent='音を消す'}});
// タグで絞る
const sel=new Set();
document.querySelectorAll('.tag').forEach(t=>t.onclick=()=>{const k=t.dataset.t; if(k==='*'){sel.clear()}else if(sel.has(k)){sel.delete(k)}else{sel.add(k)}
  document.querySelectorAll('.tag').forEach(x=>x.setAttribute('aria-pressed', x.dataset.t==='*'? String(sel.size===0): String(sel.has(x.dataset.t))));
  cards.forEach(c=>{const tg=JSON.parse(c.dataset.tags); c.classList.toggle('hide', sel.size>0 && ![...sel].every(s=>tg.includes(s)))})});
// 元の動画で前後を見る
const ov=document.querySelector('.ov'); const ovv=ov&&ov.querySelector('video'); const lab=ov&&ov.querySelector('.lab');
let stopAt=null;
function openSrc(t0,t1){ if(!ovv) return; ov.classList.add('on'); ovv.currentTime=Math.max(0,t0-5); stopAt=t1+5; lab.textContent=fmt(t0)+' – '+fmt(t1)+'（前後5秒つき）'; ovv.play().catch(()=>{}) }
function fmt(t){const m=Math.floor(t/60);return m+':'+(t-m*60).toFixed(1).padStart(4,'0')}
if(ovv){ ovv.addEventListener('timeupdate',()=>{ if(stopAt!=null && ovv.currentTime>stopAt){ovv.pause()} });
  // 元の動画が手元にあるときだけ「前後を見る」を出す
  ovv.addEventListener('loadedmetadata',()=>{document.querySelectorAll('.ctx').forEach(a=>a.hidden=false)},{once:true});
  ov.querySelector('.close').onclick=()=>{ovv.pause();ov.classList.remove('on')};
  ov.onclick=e=>{if(e.target===ov){ovv.pause();ov.classList.remove('on')}};
  document.addEventListener('keydown',e=>{if(e.key==='Escape'){ovv.pause();ov.classList.remove('on')}}); }
document.querySelectorAll('.ctx').forEach(a=>a.onclick=e=>{e.preventDefault();openSrc(+a.dataset.t0,+a.dataset.t1)});
document.querySelectorAll('.tl').forEach(tl=>tl.onclick=e=>{const r=tl.getBoundingClientRect();const t=(e.clientX-r.left)/r.width*D.duration;
  const c=cards.map(c=>[c,Math.abs((+c.dataset.t0 + +c.dataset.t1)/2-t)]).sort((a,b)=>a[1]-b[1])[0]; if(c){c[0].scrollIntoView({behavior:'smooth',block:'center'})}});
})();
"""


def md_light(text):
    """メモの最小限の書式: 空行で段落、**太字**"""
    out = []
    for para in re.split(r"\n\s*\n", (text or "").strip()):
        if not para.strip():
            continue
        p = html.escape(para.strip()).replace("\n", "<br>")
        p = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", p)
        out.append(f"<p>{p}</p>")
    return "".join(out)


def write_board(path, picks, out):
    v = picks.get("video") or {}
    items = [(k, p) for k, p in enumerate(picks.get("picks", []), 1) if p.get("clip")]
    dur = float(v.get("duration") or 1)
    ar = f"{v.get('width', 16)}/{v.get('height', 9)}"
    tags = []
    for _, p in items:
        for t in p.get("tags", []):
            if t not in tags:
                tags.append(t)
    scan = None
    scan_path = os.path.join(out, "scan.json")
    if os.path.exists(scan_path):
        try:
            with open(scan_path, encoding="utf-8") as f:
                scan = json.load(f)
        except Exception:
            scan = None
    title = picks.get("title") or ("切り抜き帳 — " + v.get("file", ""))
    h = []
    h.append("<!doctype html><html lang='ja'><head><meta charset='utf-8'>"
             "<meta name='viewport' content='width=device-width,initial-scale=1'>"
             f"<title>{html.escape(title)}</title><style>{BOARD_CSS}</style></head><body>")
    h.append("<header>")
    h.append(f"<h1>{html.escape(title)}</h1>")
    src = [f"<span>{html.escape(v.get('file', ''))}</span>", f"<span>{len(items)} 箇所</span>"]
    if picks.get("reel"):
        src.append(f"<a href='{html.escape(picks['reel'])}'>まとめリールで通して見る</a>")
    h.append("<div class='src'>" + "".join(src) + "</div>")
    # 全体の中のどこか（色の帯の上に赤で）
    h.append("<div class='tl' title='押すとその辺りのカードへ'>")
    if scan:
        for s in scan["shots"]:
            h.append(f"<div class='cs' style='left:{s['in'] / dur * 100:.3f}%;width:{s['dur'] / dur * 100 + 0.05:.3f}%;background:{s['color']}'></div>")
    for k, p in items:
        a, b = float(p["in"]), float(p["out"])
        h.append(f"<div class='pk' style='left:{a / dur * 100:.3f}%;width:{max(0.4, (b - a) / dur * 100):.3f}%'><span>{k}</span></div>")
    h.append("</div>")
    if tags:
        h.append("<div class='tags'><button class='tag' data-t='*' aria-pressed='true'>すべて</button>")
        for t in tags:
            h.append(f"<button class='tag' data-t='{html.escape(t)}' aria-pressed='false'>{html.escape(t)}</button>")
        h.append("</div>")
    h.append("</header>")
    if picks.get("overview"):
        h.append(f"<section class='ovw'><details open><summary>この動画の全体の作り</summary>"
                 f"<div class='txt'>{md_light(picks['overview'])}</div></details></section>")
    h.append("<main>")
    for k, p in items:
        c = p["clip"]
        a, b = float(p["in"]), float(p["out"])
        h.append(f"<article class='card' data-t0='{a}' data-t1='{b}' data-tags='{html.escape(json.dumps(p.get('tags', []), ensure_ascii=False))}'>")
        poster = f" poster='{html.escape(c['poster'])}'" if c.get("poster") else ""
        h.append(f"<div class='vw' style='--ar:{ar}'><video src='{html.escape(c['file'])}'{poster} muted loop playsinline preload='metadata'></video>"
                 "<button class='snd'>音を出す</button></div>")
        if c.get("strip"):
            h.append(f"<img class='strip' src='{html.escape(c['strip'])}' alt='' loading='lazy'>")
        h.append("<div class='body'>")
        h.append(f"<div class='head'><span class='no'>{k:02d}</span><h2 class='title'>{html.escape(p.get('title', ''))}</h2></div>")
        meta = [f"{tc(a)} – {tc(b)}", f"{b - a:.1f}秒"]
        h.append("<div class='meta'>" + "".join(f"<span>{m}</span>" for m in meta)
                 + (f"<a href='#' class='ctx' data-t0='{a}' data-t1='{b}' hidden>元の動画で前後を見る</a>" if v.get("path") else "")
                 + "</div>")
        if p.get("tags"):
            h.append("<div class='ctags'>" + "".join(f"<span>{html.escape(t)}</span>" for t in p["tags"]) + "</div>")
        for key, label in FIELDS:
            if p.get(key):
                h.append(f"<div class='fld {key}'><h3>{label}</h3><div>{md_light(p[key])}</div></div>")
        h.append("</div></article>")
    h.append("</main>")
    if v.get("path"):
        h.append(f"<div class='ov'><video src='{html.escape(v['path'])}' controls playsinline preload='metadata'></video>"
                 "<div class='bar'><span class='lab'></span><button class='close'>閉じる（Esc）</button></div></div>")
    h.append(f"<footer>切り抜き帳 · {len(items)} 箇所 · 自分の参考用</footer>")
    h.append(f"<script>window.BOARD={json.dumps({'duration': dur}, ensure_ascii=False)};{BOARD_JS}</script>")
    h.append("</body></html>")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(h))


# ------------------------------------------------------------------ 入口

def main():
    ap = argparse.ArgumentParser(prog="kirinuki.py", description="切り抜き帳 — 真似したい場面を動画から切り抜いて貯める")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("scan", help="ショットに分けて、切れ目・拍・色・一覧を出す")
    s.add_argument("video")
    s.add_argument("-o", "--out", help="出力先（既定: <動画名>.kirinuki/）")
    s.add_argument("--sens", type=float, default=1.0, help="切れ目の感度。上げると細かく拾う（既定 1.0）")
    s.add_argument("--thumb", type=int, default=320, help="コマの幅 px（既定 320）")
    s.add_argument("--no-audio", action="store_true", help="拍の推定をしない")
    s.set_defaults(fn=cmd_scan)

    c = sub.add_parser("cut", help="picks.json の区間を切り抜いて見本帳を作る")
    c.add_argument("picks")
    c.add_argument("--video", help="元の動画（picks.json から見つからないとき）")
    c.add_argument("-o", "--out", help="出力先（既定: picks.json と同じ場所）")
    c.add_argument("--mute", action="store_true", help="音を消す")
    c.add_argument("--pad", type=float, default=0.0, help="前後に足す秒数")
    c.add_argument("--crf", type=int, default=18, help="画質（小さいほど綺麗・重い。既定 18）")
    c.add_argument("--height", type=int, default=0, help="縦の大きさを揃える（0 = 元のまま）")
    c.add_argument("--board", default="board.html", help="見本帳のファイル名")
    c.add_argument("--no-reel", action="store_true", help="まとめリール（reel.mp4）を作らない")
    c.add_argument("--font", help="リールの文字に使う書体ファイル（日本語の出るもの）")
    c.set_defaults(fn=cmd_cut)

    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()

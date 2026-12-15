"""Quality gate + smart timing for every edit (BiBi Dec 16). Coded logs only.
  cap_y(clip, top, fh, kind)  -> caption y inside the picture where no face sits (lower strip first, never on faces)
  peak(clip)                  -> second of the strongest action in the clip (for the 2-second cold-open hook)
  drop(song, total, at)       -> song_start so the song's drop lands at second `at` of the edit
  check(video, min_sec)       -> list of problems ([] = good): too short, black screen, silent audio"""
import array, os, re, subprocess, urllib.request
CASC = {"anime": ("https://raw.githubusercontent.com/nagadomi/lbpcascade_animeface/master/lbpcascade_animeface.xml", "/tmp/animeface.xml")}

def run(cmd): return subprocess.run(cmd, capture_output=True, text=True)
def dur(p): return float(run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", p]).stdout.strip() or 0)

def _faces(clip, kind):
    """Face boxes (y0,y1 on a 1080-wide picture) from frames every 0.7 s. [] if OpenCV/cascade missing."""
    try: import cv2
    except Exception: return None
    if kind == "anime":
        url, path = CASC["anime"]
        if not os.path.exists(path):
            try: urllib.request.urlretrieve(url, path)
            except Exception: return None
    else: path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
    import glob, shutil, tempfile
    det = cv2.CascadeClassifier(path); tmp = tempfile.mkdtemp(); boxes = []
    run(["ffmpeg", "-v", "error", "-i", clip, "-vf", "fps=1.4,scale=1080:-2", "-q:v", "4", os.path.join(tmp, "f%04d.jpg")])   # ffmpeg decodes any codec (AV1 too)
    fs = sorted(glob.glob(os.path.join(tmp, "*.jpg"))); n = len(fs)
    for f in fs:
        g = cv2.imread(f, cv2.IMREAD_GRAYSCALE)
        if g is None: continue
        for (x, y, w, h) in det.detectMultiScale(cv2.equalizeHist(g), 1.1, 5, minSize=(48, 48)):
            boxes.append((y, y + h * 1.25))          # include chin/mouth below the box
    shutil.rmtree(tmp, ignore_errors=True)
    return boxes, max(n, 1)

def cap_y(clip, top, fh, kind="anime", half=48):
    """Lower strip of the picture first (rule: captions inside the video, lower part), then lower edge, then top strip."""
    r = _faces(clip, kind)
    cands = [fh - 70, fh - half - 6, 80]
    if not r: return top + cands[0]
    boxes, n = r
    def hits(y): return sum(1 for a, b in boxes if a < y + half and b > y - half)
    best = min(cands, key=lambda y: (hits(y) / n > 0.08, hits(y)))
    print("QA:cap", cands.index(best), hits(best), n, flush=True)
    return top + best

def peak(clip, win=1.4):
    """Window with the most motion (frame difference), hard cuts capped so a cut alone is not 'action'."""
    out = run(["ffmpeg", "-v", "error", "-i", clip, "-vf", "fps=10,scale=320:-2,signalstats,metadata=print:key=lavfi.signalstats.YDIF:file=-", "-f", "null", "-"]).stdout
    v = [min(float(x), 25.0) for x in re.findall(r"YDIF=([\d.]+)", out)]
    k = int(win * 10)
    if len(v) <= k: return 0.0
    s = [sum(v[i:i + k]) for i in range(len(v) - k)]
    return s.index(max(s)) / 10.0

def drop(song, total, at, fallback=45.0):
    """Biggest loudness jump (2 s after vs 2 s before) in the song, placed at second `at` of the edit."""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", song, "-ac", "1", "-ar", "4000", "-f", "s16le", "-"], capture_output=True).stdout
    a = array.array("h"); a.frombytes(raw[:len(raw) // 2 * 2]); B = 1000   # 0.25 s blocks
    e = [sum(x * x for x in a[i:i + B]) / B for i in range(0, len(a) - B, B)]
    L = len(e) / 4.0
    if L < total + 10: return fallback
    best, bt = -1, None
    for i in range(8, len(e) - 8):
        t = i / 4.0
        if t - at < 5 or t - at + total > L - 1: continue
        pre = sum(e[i - 8:i]) / 8 + 1; post = sum(e[i:i + 8]) / 8
        if post / pre > best: best, bt = post / pre, t
    if bt is None: return fallback
    print("QA:drop", round(bt, 1), round(best, 1), flush=True)
    return round(bt - at, 2)

def check(video, min_sec=15.0):
    bad = []
    d = dur(video)
    if d < min_sec: bad.append("short")
    bl = run(["ffmpeg", "-i", video, "-vf", "blackdetect=d=0.4:pix_th=0.08", "-an", "-f", "null", "-"]).stderr
    black = sum(float(x) for x in re.findall(r"black_duration:([\d.]+)", bl))
    if d and black / d > 0.12: bad.append("black")
    vd = run(["ffmpeg", "-i", video, "-af", "volumedetect", "-vn", "-f", "null", "-"]).stderr
    m = re.search(r"mean_volume: (-?[\d.]+)", vd)
    if not m or float(m.group(1)) < -38: bad.append("silent")
    print("QA:check", round(d, 1), round(black, 1), m.group(1) if m else "na", ",".join(bad) or "ok", flush=True)
    return bad

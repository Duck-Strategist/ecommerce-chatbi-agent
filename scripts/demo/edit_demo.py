"""Cut model waits, time-fit each scene, burn Chinese subtitles, append the end card, build the GIF.

usage: python scripts/demo/edit_demo.py REC_DIR END_CARD_PNG OUT_MP4 OUT_GIF FFMPEG
(FFMPEG: e.g. the binary from `uv run --no-project --with imageio-ffmpeg python -c "import imageio_ffmpeg as f; print(f.get_ffmpeg_exe())"`;
 END_CARD_PNG: slide1.png from render_portfolio.py)
"""
import bisect, json, subprocess, sys
from pathlib import Path

rec, end_png, out_mp4, out_gif, FF = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]), sys.argv[5]
work = rec / "edit"; work.mkdir(exist_ok=True)
frames = json.loads((rec / "frames.json").read_text())
marks = dict(json.loads((rec / "marks.json").read_text()))
ts = [t for _, t in frames]
FONT = "C\\:/Windows/Fonts/msyh.ttc"

SCENES = [
    ("s1", 10.0, "基于语义层与纵深安全防线的电商 ChatBI：单次问数约 3 秒，成本不到 5 厘钱"),
    ("s2", 18.0, "A/B 实测：裸模型漏扣退款算错账；语义增强版防多表膨胀、保留自然流量品类并披露口径"),
    ("s3", 16.0, "模糊提问主动一次性澄清，二轮自动改写为完整独立问句，杜绝乱猜口径"),
    ("s4", 12.0, "安全防线下沉至 AST 与数据库引擎层：双模式均零越权执行，拦截记录脱敏入审计日志"),
]


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode:
        print(r.stderr[-3000:]); sys.exit(1)
    return r.stderr


def concat_list(intervals, path):
    """ffconcat list holding exactly the kept intervals, each frame lasting until the next change."""
    lines, total = ["ffconcat version 1.0"], 0.0
    for a, b in intervals:
        i = max(0, bisect.bisect_right(ts, a) - 1)
        while i < len(frames) and (i == 0 or ts[i] < b):
            start = max(ts[i], a)
            nxt = min(ts[i + 1] if i + 1 < len(frames) else b, b)
            d = nxt - start
            if d > 0:
                lines += [f"file '{(rec / 'frames' / frames[i][0]).as_posix()}'", f"duration {d:.4f}"]
                total += d
            if i + 1 >= len(frames) or ts[i + 1] >= b:
                break
            i += 1
    lines.append(lines[-2])  # concat demuxer needs the last file repeated
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return total


parts = []
for key, target, text in SCENES:
    iv = [(marks[f"{key}_start"], marks[f"{key}_wait"]), (marks[f"{key}_ready"], marks[f"{key}_end"])]
    lst = work / f"{key}.ffconcat"
    raw = concat_list(iv, lst)
    k = max(0.75, min(1.2, target / raw))
    dur = raw * k
    (work / f"{key}.txt").write_text(text, encoding="utf-8")
    vf = (f"setpts=PTS*{k:.4f},fps=30,scale=1920:1080:flags=lanczos:out_range=tv:out_color_matrix=bt709,"
          f"drawbox=x=0:y=ih-92:w=iw:h=92:color=0x0F172A@0.72:t=fill,"
          f"drawtext=fontfile='{FONT}':textfile='{(work / f'{key}.txt').as_posix().replace(':', chr(92) + ':')}':"
          f"fontsize=36:fontcolor=white:x=(w-text_w)/2:y=h-92+(92-text_h)/2,"
          f"fade=t=in:st=0:d=0.3,fade=t=out:st={dur - 0.3:.3f}:d=0.3,format=yuv420p")
    mp4 = work / f"{key}.mp4"
    run([FF, "-y", "-hide_banner", "-f", "concat", "-safe", "0", "-i", str(lst), "-vf", vf,
         "-t", f"{dur:.3f}", "-c:v", "libx264", "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-preset", "slow", "-crf", "20", "-r", "30", str(mp4)])
    print(f"{key}: kept {raw:.1f}s -> {dur:.1f}s (x{1 / k:.2f} speed)")
    parts.append(mp4)

end = work / "end.mp4"
run([FF, "-y", "-hide_banner", "-loop", "1", "-t", "4", "-i", str(end_png),
     "-vf", "scale=1920:1080:flags=lanczos:out_range=tv:out_color_matrix=bt709,fps=30,fade=t=in:st=0:d=0.4,format=yuv420p",
     "-c:v", "libx264", "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-preset", "slow", "-crf", "18", "-r", "30", str(end)])
parts.append(end)
(work / "all.txt").write_text("".join(f"file '{p.as_posix()}'\n" for p in parts), encoding="utf-8")
run([FF, "-y", "-hide_banner", "-f", "concat", "-safe", "0", "-i", str(work / "all.txt"), "-c", "copy",
     "-movflags", "+faststart", str(out_mp4)])

# GIF: 8 s of the S07 A/B core, 960 px, 10 fps, palette-optimised
glst = work / "gif.ffconcat"
gdur = concat_list([(marks["gif_start"], marks["gif_start"] + 8.0)], glst)
run([FF, "-y", "-hide_banner", "-f", "concat", "-safe", "0", "-i", str(glst), "-vf",
     "fps=10,scale=960:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=128:stats_mode=diff[p];"
     "[b][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle", "-t", "8", "-loop", "0", str(out_gif)])
print(f"gif window {gdur:.1f}s")

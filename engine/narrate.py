# -*- coding: utf-8 -*-
"""给 Vibe 知识短片加配音（中文 TTS），再和静音画面、音效合成成片。

依赖：edge-tts（pip install edge-tts）、ffmpeg（在 PATH）、node（抽字幕时间轴用）。
用法：
  python narrate.py <工程目录> [--voice zh-CN-XiaoxiaoNeural] [--keep-mp3]
  python narrate.py <工程目录> --voice zh-CN-YunxiNeural   # 男声叙事

流程：
  1. 从 <工程>/film.js 抽 SUBS（{a, b, zh, en}：a=起始秒, b=结束秒, zh=中文字幕）
  2. 用 edge-tts 给每条 zh 文案生成配音 mp3（缓存到 audio/narration/，已存在则跳过）
  3. ffmpeg 按 a 把各条配音延迟对齐，amix 拼成 audio/narration.wav
  4. 若 audio/score.wav 存在（先跑过 audio.py 做音效），则和配音一起混入；否则仅配音
  5. 输出 renders/final.mp4（带配音；视频流直接复制，不重渲）

说明：
  - 配音文案取 SUBS 的 zh 字段，并去掉 {!词}/{词} 这类上色标记，只留文字给 TTS。
  - 配音从每条字幕的 a 时刻开始；若某条 TTS 比相邻字幕间隔长，会自然叠一点，属正常。
  - 想换音色：--voice 支持 zh-CN-XiaoxiaoNeural（女，温柔）/ YunxiNeural（男，叙事）/
    XiaoyiNeural（女，知性）等；也可设环境变量 VK_VOICE。
"""
import json, re, subprocess, sys, os
from pathlib import Path

DEFAULT_VOICE = "zh-CN-XiaoxiaoNeural"


def _native(p):
    """Git-Bash 下用户常传 POSIX 路径（/e/...），Windows 上 resolve() 会错变成 E:/e/...。
    这里把 /X/... 或 \\X\\... 规范成原生 X:/...，再 resolve()，避免路径错乱。"""
    p = Path(p)
    if os.name == "nt":
        s = str(p).replace("\\", "/")
        m = re.match(r"^/([A-Za-z])/(.*)$", s)
        if m:
            p = Path(m.group(1) + ":/" + m.group(2))
    return p.resolve()


def extract_subs(film_js):
    """用 node 解析 film.js 里的 SUBS 数组（避免手工解析 JS 字面量）。"""
    code = r'''
    const fs = require('fs');
    const s = fs.readFileSync(process.argv[1], 'utf8');
    const m = s.match(/SUBS\s*=\s*\[([\s\S]*?)\n\];/);
    if (!m) { process.stderr.write('NO_SUBS'); process.exit(2); }
    let arr;
    try { arr = eval('[' + m[1] + ']'); }
    catch (e) { process.stderr.write('EVAL_ERR ' + e.message); process.exit(3); }
    const out = arr.map(x => ({
      a: Number(x.a), b: Number(x.b),
      zh: String(x.zh || '').replace(/\{!?([^}]*)\}/g, '$1')   // 去掉 {!词}/{词} 上色标记
    })).filter(x => x.zh.trim());
    process.stdout.write(JSON.stringify(out));
    '''
    r = subprocess.run(["node", "-e", code, str(_native(film_js))],
                       capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise RuntimeError("抽取 SUBS 失败（" + str(film_js) + "）：" + r.stderr.strip())
    return json.loads(r.stdout)


def tts_lines(subs, out_dir, voice, keep_mp3=False):
    """为每条字幕生成配音 mp3，返回 mp3 路径列表。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    clips = []
    for i, s in enumerate(subs):
        mp3 = out_dir / f"{i:02d}.mp3"
        if not mp3.exists() or mp3.stat().st_size < 1000:
            print(f"  TTS [{i:02d}] {s['zh'][:24]} …")
            subprocess.run(["edge-tts", "--voice", voice, "--text", s["zh"],
                            "--write-media", str(mp3)], check=True,
                           capture_output=True, encoding="utf-8")
        else:
            print(f"  跳过已缓存 [{i:02d}]")
        if not keep_mp3:
            clips.append(mp3)
    return clips


def build_narration(clips, subs, out_wav):
    """ffmpeg：每条配音按 a(ms) 延迟后混成一路 narration.wav。"""
    inputs = []
    for f in clips:
        inputs += ["-i", str(f)]
    delay = "".join(
        f"[{i}]adelay=delays={int(max(0, subs[i]['a']) * 1000)}|{int(max(0, subs[i]['a']) * 1000)}[a{i}];"
        for i in range(len(clips)))
    mix = "".join(f"[a{i}]" for i in range(len(clips))) + \
          f"amix=inputs={len(clips)}:normalize=0[nar];[nar]volume=1.3[nar2]"
    fc = delay + mix
    cmd = ["ffmpeg", "-v", "error", "-y"] + inputs + \
          ["-filter_complex", fc, "-map", "[nar2]",
           "-ar", "48000", "-ac", "2", str(out_wav)]
    try:
        subprocess.run(cmd, check=True, capture_output=True, encoding="utf-8")
    except subprocess.CalledProcessError as e:
        raise RuntimeError("build_narration ffmpeg 失败：\n" + (e.stderr or e.stdout or str(e)))
    print("narration.wav:", out_wav)


def mux_final(proj, narr_wav):
    """把 raw.mp4（静音画面）+ score.wav（音效，可选）+ narration.wav 合成 final.mp4。"""
    raw = proj / "renders/raw.mp4"
    score = proj / "audio/score.wav"
    out = proj / "renders/final.mp4"
    if not raw.exists():
        raise RuntimeError(f"找不到静音画面 {raw}：请先跑 render.py 生成 raw.mp4")
    if score.exists():
        inputs = ["-i", str(raw), "-i", str(score), "-i", str(narr_wav)]
        fc = "[1:a][2:a]amix=inputs=2:normalize=0[a];[a]loudnorm=I=-16:TP=-1.5:LRA=11[aout]"
        cmd = ["ffmpeg", "-v", "error", "-y"] + inputs + ["-filter_complex", fc]
    else:
        inputs = ["-i", str(raw), "-i", str(narr_wav)]
        fc = "[1:a]loudnorm=I=-16:TP=-1.5:LRA=11[aout]"
        cmd = ["ffmpeg", "-v", "error", "-y"] + inputs + ["-filter_complex", fc]
    cmd += ["-map", "0:v", "-map", "[aout]", "-c:v", "copy",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-shortest", str(out)]
    try:
        subprocess.run(cmd, check=True, capture_output=True, encoding="utf-8")
    except subprocess.CalledProcessError as e:
        raise RuntimeError("mux_final ffmpeg 失败：\n" + (e.stderr or e.stdout or str(e)))
    print("done", out)


if __name__ == "__main__":
    a = sys.argv[1:]
    if not a or a[0] in ("-h", "--help"):
        print(__doc__); sys.exit(0)
    proj = _native(a[0])
    voice = os.environ.get("VK_VOICE")
    keep = "--keep-mp3" in a
    if "--voice" in a:
        voice = a[a.index("--voice") + 1]
    voice = voice or DEFAULT_VOICE
    keep = keep or "--keep-mp3" in a
    film_js = proj / "film.js"
    if not film_js.exists():
        sys.exit(f"找不到 {film_js}")
    print(f"配音声音：{voice}")
    subs = extract_subs(film_js)
    print(f"字幕条数：{len(subs)}")
    clips = tts_lines(subs, proj / "audio/narration", voice, keep)
    narr_wav = proj / "audio/narration.wav"
    build_narration(clips, subs, narr_wav)
    mux_final(proj, narr_wav)

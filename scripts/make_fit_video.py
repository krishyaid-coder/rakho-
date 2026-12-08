#!/usr/bin/env python3
"""Silent 16:9 film of the Sluice / Rakho fit guide. LinkedIn-safe AAC remux."""

from __future__ import annotations

import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "docs" / "assets" / "_preview" / "fit"
VIDEO = ROOT / "docs" / "assets" / "fit-guide.mp4"
POSTER = ROOT / "docs" / "assets" / "fit-guide-poster.png"
GIF = ROOT / "docs" / "assets" / "fit-guide.gif"

W, H = 1920, 1080
BG = (12, 11, 10)
INK = (244, 240, 230)
DIM = (154, 147, 136)
MUTE = (106, 100, 92)
SAFFRON = (224, 134, 60)
RED = (196, 92, 82)
GREEN = (127, 176, 119)
MAYBE = (201, 164, 92)
PAPER = (22, 20, 16)
LINE = (46, 42, 36)

HOLD = 3.4
HOLDS = [3.4, 3.8, 3.4, 3.6, 4.2, 3.8, 3.6, 4.4, 3.8, 3.6]

FONT = "/System/Library/Fonts/Supplemental/Arial.ttf"
FONT_B = "/System/Library/Fonts/Supplemental/Arial Bold.ttf"
MONO = "/System/Library/Fonts/Supplemental/Courier New.ttf"
MONO_B = "/System/Library/Fonts/Supplemental/Courier New Bold.ttf"


def font(path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size)


def tw(draw: ImageDraw.ImageDraw, text: str, fnt: ImageFont.FreeTypeFont) -> int:
    return int(draw.textbbox((0, 0), text, font=fnt)[2])


def rounded(draw: ImageDraw.ImageDraw, box, fill, outline=None, width=2, radius=4) -> None:
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)


def header(draw: ImageDraw.ImageDraw, step: str) -> None:
    mark = font(FONT_B, 40)
    draw.text((80, 48), "rakho", font=mark, fill=INK)
    dx = 80 + tw(draw, "rakho", mark) + 12
    draw.ellipse((dx, 62, dx + 14, 76), fill=SAFFRON)
    lab = font(FONT, 26)
    draw.text((W - 80 - tw(draw, step, lab), 56), step, font=lab, fill=MUTE)
    draw.line((80, 112, W - 80, 112), fill=LINE, width=2)


def footer(draw: ImageDraw.ImageDraw, caption: str) -> None:
    f = font(FONT, 24)
    draw.line((80, H - 90, W - 80, H - 90), fill=LINE, width=2)
    draw.text((80, H - 66), caption, font=f, fill=MUTE)


def title_block(draw: ImageDraw.ImageDraw, title: str, sub: str) -> None:
    draw.text((80, 148), title, font=font(FONT_B, 52), fill=INK)
    draw.text((80, 220), sub, font=font(FONT, 30), fill=DIM)


def make_base() -> tuple[Image.Image, ImageDraw.ImageDraw]:
    im = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(im)
    draw.rectangle((0, 0, 8, H), fill=SAFFRON)
    for i in range(-H, W, 28):
        draw.line((i, 112, i + H - 202, H - 90), fill=(28, 24, 20), width=1)
    return im, draw


def kicker(draw: ImageDraw.ImageDraw, xy, text: str) -> None:
    draw.text(xy, text.upper(), font=font(MONO, 18), fill=MUTE)


def stamp(im: Image.Image, xy, word: str, color: tuple[int, int, int]) -> None:
    fnt = font(FONT_B, 22)
    dummy = ImageDraw.Draw(im)
    word = word.upper()
    width = tw(dummy, word, fnt) + 28
    height = 44
    layer = Image.new("RGBA", (width + 50, height + 50), (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    ld.rectangle((18, 18, 18 + width, 18 + height), outline=color + (255,), width=3)
    ld.text((32, 26), word, font=fnt, fill=color + (255,))
    rot = layer.rotate(9, expand=True, resample=Image.Resampling.BICUBIC)
    im.paste(rot, (xy[0] - 10, xy[1] - 16), rot)


def ticket(
    im: Image.Image,
    xy,
    w: int,
    h: int,
    band: str,
    kicker_text: str,
    name: str,
    body: str,
) -> None:
    x, y = xy
    draw = ImageDraw.Draw(im)
    color = {"fit": GREEN, "skip": RED, "maybe": MAYBE}.get(band, LINE)
    outline = color if band != "skip" else LINE
    rounded(draw, (x, y, x + w, y + h), PAPER, outline, 3, 4)
    kicker(draw, (x + 28, y + 24), kicker_text)
    draw.text((x + 28, y + 56), name, font=font(FONT_B, 36), fill=color if band != "skip" else INK)
    yy = y + 112
    for line in body.split("\n"):
        draw.text((x + 28, yy), line, font=font(FONT, 26), fill=DIM)
        yy += 36
    stamp(im, (x + w - 150, y + 18), band, color)


def paste_box(im: Image.Image, xy, w: int, h: int, label: str, lines: list[str]) -> None:
    x, y = xy
    draw = ImageDraw.Draw(im)
    rounded(draw, (x, y, x + w, y + h), PAPER, LINE, 2, 4)
    draw.rectangle((x, y, x + 8, y + h), fill=SAFFRON)
    kicker(draw, (x + 28, y + 22), label)
    yy = y + 58
    for line in lines:
        draw.text((x + 28, yy), line, font=font(FONT, 28), fill=INK)
        yy += 40


def scene_title() -> Image.Image:
    im, d = make_base()
    header(d, "01  /  10")
    d.text((80, 300), "Most library pages", font=font(FONT, 42), fill=DIM)
    d.text((80, 360), "cannot say no.", font=font(FONT_B, 88), fill=INK)
    d.text((80, 490), "This one can.", font=font(FONT_B, 88), fill=SAFFRON)
    d.text((80, 640), "A local fit guide for Sluice and Rakho.", font=font(FONT, 34), fill=DIM)
    footer(d, "Not a runtime API. A docs page that is allowed to turn you away.")
    return im


def scene_jobs() -> Image.Image:
    im, d = make_base()
    header(d, "02  /  10")
    title_block(d, "Two jobs. Not the same SQLite.", "Blocking a call does not write a memory.")
    ticket(
        im, (80, 340), 840, 520, "skip", "tool wire", "Sluice",
        "Untrusted input, then a later call.\nPay, mail, write. Session taint.",
    )
    ticket(
        im, (1000, 340), 840, 520, "skip", "notebook", "Rakho",
        "Inspect before keep. One actor.\nForget deletes the vectors.",
    )
    footer(d, "Skip is the idle state. Fit has to be earned from the source.")
    return im


def scene_page() -> Image.Image:
    im, d = make_base()
    header(d, "03  /  10")
    title_block(d, "docs/fit.html", "Static file on your machine. You can read every line.")
    paste_box(
        im,
        (80, 360),
        1760,
        520,
        "what you drop in",
        [
            "A public GitHub URL",
            "What the agent actually does",
            "Worries the README skips",
            "",
            "No key: local detectors.  CLI if you want a model.",
        ],
    )
    footer(d, "PayPal invoices is one example. It is not the product.")
    return im


def scene_faq_in() -> Image.Image:
    im, d = make_base()
    header(d, "04  /  10")
    title_block(d, "First: a public FAQ bot.", "No logins. No tool calls. No per-user diary.")
    paste_box(
        im,
        (80, 360),
        1760,
        520,
        "what it does",
        [
            "Public FAQ bot over a fixed help center.",
            "No logins, no tool calls, no per-user diary.",
            "",
            "People asked if we need agent memory anyway.",
            "Also worried about prompt injection in the questions.",
        ],
    )
    footer(d, "A worry is a question, not architecture.")
    return im


def scene_faq_out() -> Image.Image:
    im, d = make_base()
    header(d, "05  /  10")
    title_block(d, "Skip. Skip.", "Neither library belongs here.")
    ticket(
        im, (80, 340), 840, 520, "skip", "tool wire", "Sluice",
        "No later tool call from what it read.",
    )
    ticket(
        im, (1000, 340), 840, 520, "skip", "notebook", "Rakho",
        "Nothing to remember across people.",
    )
    footer(d, "Skip is a valid answer. Most landing pages cannot say this.")
    return im


def scene_caveat() -> Image.Image:
    im, d = make_base()
    header(d, "06  /  10")
    title_block(d, "A skip off a thin README is not proof.", "I only read README, manifests, and what you typed.")
    rounded(d, (80, 360, 1840, 880), PAPER, MAYBE, 3, 4)
    d.rectangle((80, 360, 88, 880), fill=MAYBE)
    lines = [
        "If the hop exists off-README, paste it.",
        "Denials do not count as architecture.",
        '"We are NOT an MCP tool" is not a Sluice fit.',
        "Prompt-injection talk without a later call is not a hop.",
        "",
        "Paste what the agent actually does before you walk away.",
    ]
    yy = 410
    for line in lines:
        d.text((120, yy), line, font=font(FONT, 32), fill=INK if line else DIM)
        yy += 52
    footer(d, "Honest skip. Not a confident skip from a shallow read.")
    return im


def scene_paypal_in() -> Image.Image:
    im, d = make_base()
    header(d, "07  /  10")
    title_block(d, "Then a money agent.", "PayPal is one example. Paste your own repo.")
    paste_box(
        im,
        (80, 360),
        1760,
        520,
        "github.com/krishyaid-coder/PayPal-Hackathon-x-sluice",
        [
            "Reads invoice files, then create_invoice.",
            "Poisoned files must not become a payee.",
            "Krishy should remember what was blocked.",
            "Forget must wipe the notes, not only hide them.",
            "Sluice on the money call does not replace a diary.",
        ],
    )
    footer(d, "Untrusted read, then a later call, plus someone to remember.")
    return im


def scene_paypal_out() -> Image.Image:
    im, d = make_base()
    header(d, "08  /  10")
    title_block(d, "Fit. Fit.", "Wire and notebook. Still not the same SQLite.")
    ticket(
        im, (80, 340), 840, 520, "fit", "tool wire", "Sluice",
        "Scan and session taint on the second hop.",
    )
    ticket(
        im, (1000, 340), 840, 520, "fit", "notebook", "Rakho",
        "Inspect, one actor, forget deletes vectors.",
    )
    footer(d, "Install only what you can point to in the source.")
    return im


def scene_run() -> Image.Image:
    im, d = make_base()
    header(d, "09  /  10")
    title_block(d, "Pull it locally.", "No Rakho server. CLI if you bring a model key.")
    rounded(d, (80, 360, 1840, 880), (16, 15, 13), LINE, 2, 4)
    d.ellipse((120, 392, 144, 416), fill=RED)
    d.ellipse((164, 392, 188, 416), fill=SAFFRON)
    d.ellipse((208, 392, 232, 416), fill=GREEN)
    lines = [
        ("$  cd docs && python3 -m http.server 8765", INK),
        ("   open  http://127.0.0.1:8765/fit.html", DIM),
        ("", DIM),
        ("$  python3 scripts/fit_byok.py --idea \"your agent\" \\", INK),
        ("     --concerns \"GDPR forget\" --source-file README.md", INK),
        ("", DIM),
        ("   Key stays in the shell. Prompt is docs/fit-prompt.md", SAFFRON),
    ]
    yy = 460
    for text, color in lines:
        d.text((120, yy), text, font=font(MONO, 30), fill=color)
        yy += 48
    footer(d, "Branch: feat/nikaalo-honest until it lands on main.")
    return im


def scene_end() -> Image.Image:
    im, d = make_base()
    header(d, "10  /  10")
    d.text((80, 340), "Skip is first-class.", font=font(FONT_B, 72), fill=INK)
    d.text((80, 440), "github.com/krishyaid-coder/rakho-", font=font(FONT, 40), fill=SAFFRON)
    d.text((80, 540), "docs/fit.html", font=font(MONO, 32), fill=DIM)
    d.text((80, 640), "Sluice on the wire. Rakho in the notebook. Or neither.", font=font(FONT, 32), fill=DIM)
    footer(d, "rakho  ·  inspect before you keep")
    return im


def encode_mp4(concat: Path) -> None:
    tmp = VIDEO.with_suffix(".tmp.mp4")
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "concat", "-safe", "0", "-i", str(concat),
            "-f", "lavfi", "-i", "sine=frequency=20:sample_rate=44100",
            "-map", "0:v:0", "-map", "1:a:0",
            "-vf", "fps=30,format=yuv420p,setsar=1",
            "-c:v", "libx264", "-profile:v", "high", "-level", "4.0",
            "-pix_fmt", "yuv420p", "-preset", "medium", "-crf", "18",
            "-maxrate", "8M", "-bufsize", "16M",
            "-r", "30", "-g", "60", "-bf", "0", "-fps_mode", "cfr",
            "-color_primaries", "bt709", "-color_trc", "bt709",
            "-colorspace", "bt709", "-color_range", "tv",
            "-af", "volume=-70dB", "-c:a", "aac", "-b:a", "128k",
            "-ar", "44100", "-ac", "2", "-shortest",
            "-movflags", "+faststart",
            str(tmp),
        ],
        check=True,
    )
    tmp.replace(VIDEO)


def encode_gif(frames: list[Image.Image]) -> None:
    """Short loop of skip vs fit for README / Discord."""
    picks = [frames[4], frames[7]]  # skip/skip then fit/fit
    gif_dir = OUT_DIR / "gif"
    gif_dir.mkdir(parents=True, exist_ok=True)
    scaled = []
    for i, im in enumerate(picks):
        small = im.resize((960, 540), Image.Resampling.LANCZOS)
        p = gif_dir / f"g{i:02d}.png"
        small.save(p)
        scaled.append(p)
    palette = gif_dir / "palette.png"
    # Hold each verdict ~1.6s at 12fps by repeating files in concat-like input.
    # Simpler: palettegen from two stills with framerate 1 then speed up.
    list_path = gif_dir / "gif.txt"
    list_path.write_text(
        f"file '{scaled[0]}'\nduration 1.8\nfile '{scaled[1]}'\nduration 1.8\nfile '{scaled[1]}'\n"
    )
    subprocess.run(
        [
            "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(list_path),
            "-vf", "fps=8,scale=960:540:flags=lanczos,palettegen=stats_mode=diff",
            str(palette),
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(list_path),
            "-i", str(palette),
            "-lavfi", "fps=8,scale=960:540:flags=lanczos [x]; [x][1:v] paletteuse=dither=bayer:bayer_scale=4",
            "-loop", "0",
            str(GIF),
        ],
        check=True,
        capture_output=True,
    )


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    frames = [
        scene_title(),
        scene_jobs(),
        scene_page(),
        scene_faq_in(),
        scene_faq_out(),
        scene_caveat(),
        scene_paypal_in(),
        scene_paypal_out(),
        scene_run(),
        scene_end(),
    ]
    paths = []
    for i, im in enumerate(frames, 1):
        p = OUT_DIR / f"frame_{i:02d}.png"
        im.save(p, "PNG")
        paths.append(p)
    frames[0].save(POSTER, "PNG")

    concat = OUT_DIR / "concat.txt"
    lines = []
    for i, p in enumerate(paths):
        lines.append(f"file '{p}'")
        lines.append(f"duration {HOLDS[i] if i < len(HOLDS) else HOLD}")
    lines.append(f"file '{paths[-1]}'")
    concat.write_text("\n".join(lines) + "\n")

    encode_mp4(concat)
    encode_gif(frames)
    print(VIDEO, VIDEO.stat().st_size)
    print(POSTER, POSTER.stat().st_size)
    print(GIF, GIF.stat().st_size)


if __name__ == "__main__":
    main()

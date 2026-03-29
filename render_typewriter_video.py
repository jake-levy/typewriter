#!/usr/bin/env python3
"""Render a typewriter-style text animation to MP4.

Usage:
    python3 render_typewriter_video.py

The easiest way to edit the content is through `CONTENT["segments"]`.
Each segment carries its own color, so you do not need to count indices.

If you prefer raw text plus character spans, replace `CONTENT` with:

    CONTENT = {
        "text": "Hello\nWorld",
        "color_spans": [
            {"start": 0, "end": 5, "color": "#1e7bf6"},
        ],
    }
"""

from __future__ import annotations

from pathlib import Path
import math
import shutil
import subprocess
from typing import Sequence

from PIL import Image, ImageDraw, ImageFont


WIDTH = 1280
HEIGHT = 720
FPS = 30
FONT_SIZE = 64
FONT_QUERY = "DejaVu Sans Bold"
OUTPUT_PATH = Path("generated_type_demo.mp4")

BACKGROUND_COLOR = "#f4f4f8"
DEFAULT_TEXT_COLOR = "#27272f"
CURSOR_COLOR = "#27272f"
CURSOR_WIDTH = 4
LINE_SPACING = 12
TYPING_CPS = 18.0
HOLD_SECONDS = 1.5
CURSOR_BLINK_PERIOD = 0.8
COUNT_NEWLINES_IN_TIMING = True
SHOW_FIRST_CHAR_ON_FIRST_FRAME = True

CONTENT = {
    "segments": [
        {"text": "The following are trained with ", "color": "#27272f"},
        {"text": "RL.", "color": "#1f7aff"},
        {"text": "\n", "color": "#27272f"},
        {"text": "No reward tuning. No demos.", "color": "#1f7aff"},
    ],
}

def parse_hex_color(value: str) -> tuple[int, int, int]:
    color = value.strip().lstrip("#")
    if len(color) != 6:
        raise ValueError(f"Expected 6-digit hex color, got: {value!r}")
    return tuple(int(color[i : i + 2], 16) for i in (0, 2, 4))


def measure_text_width(font: ImageFont.FreeTypeFont, text: str) -> float:
    if not text:
        return 0.0
    if hasattr(font, "getlength"):
        return float(font.getlength(text))
    bbox = font.getbbox(text)
    return float(bbox[2] - bbox[0])


def resolve_font_path(font_query: str) -> str:
    candidate = Path(font_query).expanduser()
    if candidate.exists():
        return str(candidate)

    if not shutil.which("fc-match"):
        raise RuntimeError(
            "Font lookup requires `fc-match`, or set FONT_QUERY to a .ttf path."
        )

    result = subprocess.run(
        ["fc-match", "-f", "%{file}\n", font_query],
        check=True,
        capture_output=True,
        text=True,
    )
    font_path = result.stdout.strip().splitlines()[0]
    if not font_path:
        raise RuntimeError(f"Could not resolve a font for {font_query!r}")
    return font_path


def flatten_content(
    content: dict,
    default_color: tuple[int, int, int],
) -> tuple[str, list[tuple[int, int, int]]]:
    if "segments" in content:
        text_parts: list[str] = []
        char_colors: list[tuple[int, int, int]] = []
        for segment in content["segments"]:
            segment_text = segment["text"]
            segment_color = parse_hex_color(segment.get("color", DEFAULT_TEXT_COLOR))
            text_parts.append(segment_text)
            char_colors.extend([segment_color] * len(segment_text))
        return "".join(text_parts), char_colors

    text = content["text"]
    char_colors = [default_color for _ in text]
    for span in content.get("color_spans", []):
        start = span["start"]
        end = span["end"]
        color = parse_hex_color(span["color"])
        if start < 0 or end < start or end > len(text):
            raise ValueError(f"Invalid color span: {span}")
        for index in range(start, end):
            char_colors[index] = color
    return text, char_colors


def build_reveal_prefixes(text: str, count_newlines_in_timing: bool) -> list[int]:
    reveal_prefixes = [
        index + 1
        for index, char in enumerate(text)
        if count_newlines_in_timing or char != "\n"
    ]
    if text and not reveal_prefixes:
        return [len(text)]
    return reveal_prefixes


def reveal_prefix_for_time(
    elapsed_seconds: float,
    reveal_prefixes: Sequence[int],
    typing_cps: float,
    show_first_char_on_first_frame: bool,
) -> tuple[int, bool, float]:
    if not reveal_prefixes:
        return 0, True, 0.0

    if show_first_char_on_first_frame:
        completed_steps = min(len(reveal_prefixes), int(elapsed_seconds * typing_cps) + 1)
        typing_duration = max(0.0, (len(reveal_prefixes) - 1) / typing_cps)
    else:
        completed_steps = min(len(reveal_prefixes), int(elapsed_seconds * typing_cps))
        typing_duration = len(reveal_prefixes) / typing_cps

    prefix_length = reveal_prefixes[completed_steps - 1] if completed_steps else 0
    finished = completed_steps >= len(reveal_prefixes)
    hold_elapsed = max(0.0, elapsed_seconds - typing_duration)
    return prefix_length, finished, hold_elapsed


def cursor_visible_after_typing(hold_elapsed: float, blink_period: float) -> bool:
    if blink_period <= 0:
        return True
    phase = hold_elapsed % blink_period
    return phase < (blink_period / 2.0)


def render_frame(
    text: str,
    char_colors: Sequence[tuple[int, int, int]],
    visible_prefix: int,
    cursor_visible: bool,
    font: ImageFont.FreeTypeFont,
    ascent: int,
    descent: int,
) -> Image.Image:
    image = Image.new("RGB", (WIDTH, HEIGHT), parse_hex_color(BACKGROUND_COLOR))
    draw = ImageDraw.Draw(image)

    visible_text = text[:visible_prefix]
    lines = visible_text.split("\n") if visible_text else [""]
    line_height = ascent + descent + LINE_SPACING
    line_widths = [measure_text_width(font, line) for line in lines]
    block_height = (len(lines) * (ascent + descent)) + (
        max(0, len(lines) - 1) * LINE_SPACING
    )
    top_y = (HEIGHT - block_height) / 2.0
    baseline_ys = [top_y + ascent + (line_index * line_height) for line_index in range(len(lines))]
    line_start_xs = [(WIDTH - line_widths[line_index]) / 2.0 for line_index in range(len(lines))]

    global_index = 0
    for line_index, line in enumerate(lines):
        line_start_x = line_start_xs[line_index]
        baseline_y = baseline_ys[line_index]

        prefix_widths = [0.0]
        for char_index in range(1, len(line) + 1):
            prefix_widths.append(measure_text_width(font, line[:char_index]))

        for char_index, char in enumerate(line):
            draw.text(
                (line_start_x + prefix_widths[char_index], baseline_y),
                char,
                fill=char_colors[global_index],
                font=font,
                anchor="ls",
            )
            global_index += 1

        if line_index < len(lines) - 1:
            global_index += 1

    if cursor_visible:
        cursor_x = round(line_start_xs[-1] + line_widths[-1])
        cursor_top = round(baseline_ys[-1] - ascent)
        cursor_bottom = round(baseline_ys[-1] + descent)
        draw.line(
            [(cursor_x, cursor_top), (cursor_x, cursor_bottom)],
            fill=parse_hex_color(CURSOR_COLOR),
            width=CURSOR_WIDTH,
        )

    return image


def encode_video(frame_count: int, frame_renderer) -> None:
    ffmpeg_path = shutil.which("ffmpeg")
    if not ffmpeg_path:
        raise RuntimeError("`ffmpeg` is required to encode the output video.")

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    command = [
        ffmpeg_path,
        "-y",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{WIDTH}x{HEIGHT}",
        "-r",
        str(FPS),
        "-i",
        "-",
        "-an",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        str(OUTPUT_PATH),
    ]

    process = subprocess.Popen(command, stdin=subprocess.PIPE)
    try:
        assert process.stdin is not None
        for frame_index in range(frame_count):
            frame = frame_renderer(frame_index)
            process.stdin.write(frame.tobytes())
        process.stdin.close()
        return_code = process.wait()
    except Exception:
        process.kill()
        raise

    if return_code != 0:
        raise RuntimeError(f"ffmpeg exited with status {return_code}")


def main() -> None:
    default_color = parse_hex_color(DEFAULT_TEXT_COLOR)
    text, char_colors = flatten_content(CONTENT, default_color)
    if len(char_colors) != len(text):
        raise AssertionError("Text and color arrays must have matching lengths.")

    font_path = resolve_font_path(FONT_QUERY)
    font = ImageFont.truetype(font_path, FONT_SIZE)
    ascent, descent = font.getmetrics()
    reveal_prefixes = build_reveal_prefixes(text, COUNT_NEWLINES_IN_TIMING)

    if reveal_prefixes:
        if SHOW_FIRST_CHAR_ON_FIRST_FRAME:
            typing_duration = max(0.0, (len(reveal_prefixes) - 1) / TYPING_CPS)
        else:
            typing_duration = len(reveal_prefixes) / TYPING_CPS
    else:
        typing_duration = 0.0
    total_duration = typing_duration + HOLD_SECONDS
    frame_count = max(1, math.ceil(total_duration * FPS))

    def frame_renderer(frame_index: int) -> Image.Image:
        elapsed_seconds = frame_index / FPS
        visible_prefix, typing_finished, hold_elapsed = reveal_prefix_for_time(
            elapsed_seconds=elapsed_seconds,
            reveal_prefixes=reveal_prefixes,
            typing_cps=TYPING_CPS,
            show_first_char_on_first_frame=SHOW_FIRST_CHAR_ON_FIRST_FRAME,
        )

        if typing_finished:
            cursor_visible = cursor_visible_after_typing(
                hold_elapsed=hold_elapsed,
                blink_period=CURSOR_BLINK_PERIOD,
            )
        else:
            cursor_visible = True

        return render_frame(
            text=text,
            char_colors=char_colors,
            visible_prefix=visible_prefix,
            cursor_visible=cursor_visible,
            font=font,
            ascent=ascent,
            descent=descent,
        )

    encode_video(frame_count=frame_count, frame_renderer=frame_renderer)
    print(f"Wrote {OUTPUT_PATH}")


if __name__ == "__main__":
    main()

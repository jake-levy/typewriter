#!/usr/bin/env python3
"""Render a typewriter-style text animation to MP4.

Usage:
    python3 render_typewriter_video.py path/to/config.yaml
"""

from __future__ import annotations

import argparse
from pathlib import Path
import math
import re
import shutil
import subprocess
from typing import Any, Sequence

from PIL import Image, ImageDraw, ImageFont
import yaml


DEFAULT_CONFIG: dict[str, Any] = {
    "width": 1280,
    "height": 720,
    "fps": 30,
    "font_size": 64,
    "font_query": "DejaVu Sans",
    "bold": False,
    "output_path": "generated_type_demo.mp4",
    "background_color": "#ffffff",
    "default_text_color": "#27272f",
    "cursor_color": "#27272f",
    "cursor_width": 4,
    "horizontal_padding": 96,
    "line_spacing": 12,
    "typing_cps": 18.0,
    "hold_seconds": 1.5,
    "cursor_blink_period": 0.8,
    "count_newlines_in_timing": True,
    "show_first_char_on_first_frame": True,
    "content": {
        "segments": [
            {"text": "The following are trained with ", "color": "#27272f"},
            {"text": "RL.", "color": "#1f7aff"},
            {"text": "\n", "color": "#27272f"},
            {"text": "No reward tuning. No demos.", "color": "#1f7aff"},
        ]
    },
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


def resolve_font_path(font_query: str, bold: bool, base_dir: Path) -> str:
    candidates = [Path(font_query).expanduser()]
    relative_candidate = (base_dir / font_query).expanduser()
    if relative_candidate not in candidates:
        candidates.append(relative_candidate)

    for candidate in candidates:
        if candidate.exists():
            return str(candidate)

    if not shutil.which("fc-match"):
        raise RuntimeError(
            "Font lookup requires `fc-match`, or set FONT_QUERY to a .ttf path."
        )

    font_queries = [font_query]
    if bold:
        font_queries.insert(0, f"{font_query}:style=Bold")

    for resolved_query in font_queries:
        result = subprocess.run(
            ["fc-match", "-f", "%{file}\n", resolved_query],
            check=True,
            capture_output=True,
            text=True,
        )
        font_path = result.stdout.strip().splitlines()[0]
        if font_path:
            return font_path

    raise RuntimeError(f"Could not resolve a font for {font_query!r}")


def flatten_content(
    content: dict,
    default_color: tuple[int, int, int],
) -> tuple[str, list[tuple[int, int, int]]]:
    if "segments" in content:
        text_parts: list[str] = []
        char_colors: list[tuple[int, int, int]] = []
        for segment in content["segments"]:
            segment_text = segment["text"]
            segment_color = parse_hex_color(segment.get("color", "#000000"))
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


def split_token_to_fit(
    token: str,
    font: ImageFont.FreeTypeFont,
    max_width: float,
) -> tuple[str, str]:
    if not token:
        return "", ""

    best_end = 1
    for end_index in range(1, len(token) + 1):
        candidate = token[:end_index]
        if measure_text_width(font, candidate) <= max_width or end_index == 1:
            best_end = end_index
        else:
            break
    return token[:best_end], token[best_end:]


def wrap_paragraph(
    paragraph: str,
    start_index: int,
    font: ImageFont.FreeTypeFont,
    max_width: float,
) -> list[tuple[str, int]]:
    if paragraph == "":
        return [("", start_index)]

    lines: list[tuple[str, int]] = []
    current_line = ""
    current_start = start_index
    tokens = re.findall(r"\S+\s*|\s+", paragraph)

    for token in tokens:
        remaining = token
        while remaining:
            candidate = current_line + remaining
            if measure_text_width(font, candidate) <= max_width:
                current_line = candidate
                remaining = ""
                continue

            if current_line:
                lines.append((current_line, current_start))
                current_start += len(current_line)
                current_line = ""
                continue

            fitting_prefix, remaining = split_token_to_fit(remaining, font, max_width)
            lines.append((fitting_prefix, current_start))
            current_start += len(fitting_prefix)

    if current_line or not lines:
        lines.append((current_line, current_start))

    return lines


def wrap_visible_text(
    visible_text: str,
    font: ImageFont.FreeTypeFont,
    max_width: float,
) -> list[tuple[str, int]]:
    if not visible_text:
        return [("", 0)]

    wrapped_lines: list[tuple[str, int]] = []
    source_index = 0
    paragraphs = visible_text.split("\n")

    for paragraph_index, paragraph in enumerate(paragraphs):
        wrapped_lines.extend(
            wrap_paragraph(
                paragraph=paragraph,
                start_index=source_index,
                font=font,
                max_width=max_width,
            )
        )
        source_index += len(paragraph)
        if paragraph_index < len(paragraphs) - 1:
            source_index += 1

    return wrapped_lines


def render_frame(
    text: str,
    char_colors: Sequence[tuple[int, int, int]],
    visible_prefix: int,
    cursor_visible: bool,
    font: ImageFont.FreeTypeFont,
    ascent: int,
    descent: int,
    width: int,
    height: int,
    background_color: str,
    line_spacing: int,
    cursor_color: str,
    cursor_width: int,
    horizontal_padding: int,
) -> Image.Image:
    image = Image.new("RGB", (width, height), parse_hex_color(background_color))
    draw = ImageDraw.Draw(image)

    visible_text = text[:visible_prefix]
    max_text_width = max(1, width - (2 * horizontal_padding) - cursor_width)
    wrapped_lines = wrap_visible_text(
        visible_text=visible_text,
        font=font,
        max_width=max_text_width,
    )
    line_height = ascent + descent + line_spacing
    line_widths = [measure_text_width(font, line_text) for line_text, _ in wrapped_lines]
    block_height = (len(wrapped_lines) * (ascent + descent)) + (
        max(0, len(wrapped_lines) - 1) * line_spacing
    )
    top_y = (height - block_height) / 2.0
    baseline_ys = [top_y + ascent + (line_index * line_height) for line_index in range(len(wrapped_lines))]
    line_start_xs = [(width - line_widths[line_index]) / 2.0 for line_index in range(len(wrapped_lines))]

    for line_index, (line, source_start_index) in enumerate(wrapped_lines):
        line_start_x = line_start_xs[line_index]
        baseline_y = baseline_ys[line_index]

        prefix_widths = [0.0]
        for char_index in range(1, len(line) + 1):
            prefix_widths.append(measure_text_width(font, line[:char_index]))

        for char_index, char in enumerate(line):
            draw.text(
                (line_start_x + prefix_widths[char_index], baseline_y),
                char,
                fill=char_colors[source_start_index + char_index],
                font=font,
                anchor="ls",
            )

    if cursor_visible:
        cursor_x = round(line_start_xs[-1] + line_widths[-1])
        cursor_top = round(baseline_ys[-1] - ascent)
        cursor_bottom = round(baseline_ys[-1] + descent)
        draw.line(
            [(cursor_x, cursor_top), (cursor_x, cursor_bottom)],
            fill=parse_hex_color(cursor_color),
            width=cursor_width,
        )

    return image


def encode_video(frame_count: int, frame_renderer, width: int, height: int, fps: int, output_path: Path) -> None:
    ffmpeg_path = shutil.which("ffmpeg")
    if not ffmpeg_path:
        raise RuntimeError("`ffmpeg` is required to encode the output video.")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    command = [
        ffmpeg_path,
        "-y",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{width}x{height}",
        "-r",
        str(fps),
        "-i",
        "-",
        "-an",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        str(output_path),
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


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Render a typewriter-style text animation from a YAML config.",
    )
    parser.add_argument("config_path", help="Path to the YAML config file.")
    return parser.parse_args()


def load_config(config_path: Path) -> dict[str, Any]:
    raw = yaml.safe_load(config_path.read_text())
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("The YAML config must contain a top-level mapping.")

    config = dict(DEFAULT_CONFIG)
    config.update({key: value for key, value in raw.items() if key != "content"})

    raw_content = raw.get("content")
    if raw_content is None:
        legacy_content_keys = ("segments", "text", "color_spans")
        if any(key in raw for key in legacy_content_keys):
            raw_content = {key: raw[key] for key in legacy_content_keys if key in raw}

    if raw_content is None:
        config["content"] = DEFAULT_CONFIG["content"]
    elif not isinstance(raw_content, dict):
        raise ValueError("`content` must be a mapping.")
    else:
        config["content"] = raw_content

    return config


def resolve_output_path(output_value: str, config_path: Path) -> Path:
    output_path = Path(output_value).expanduser()
    if output_path.is_absolute():
        return output_path
    return (config_path.parent / output_path).resolve()


def main() -> None:
    args = parse_args()
    config_path = Path(args.config_path).expanduser().resolve()
    config = load_config(config_path)

    width = int(config["width"])
    height = int(config["height"])
    fps = int(config["fps"])
    font_size = int(config["font_size"])
    font_query = str(config["font_query"])
    bold = bool(config["bold"])
    output_path = resolve_output_path(str(config["output_path"]), config_path)
    background_color = str(config["background_color"])
    default_text_color = str(config["default_text_color"])
    cursor_color = str(config["cursor_color"])
    cursor_width = int(config["cursor_width"])
    horizontal_padding = int(config["horizontal_padding"])
    line_spacing = int(config["line_spacing"])
    typing_cps = float(config["typing_cps"])
    hold_seconds = float(config["hold_seconds"])
    cursor_blink_period = float(config["cursor_blink_period"])
    count_newlines_in_timing = bool(config["count_newlines_in_timing"])
    show_first_char_on_first_frame = bool(config["show_first_char_on_first_frame"])

    default_color = parse_hex_color(default_text_color)
    text, char_colors = flatten_content(config["content"], default_color)
    if len(char_colors) != len(text):
        raise AssertionError("Text and color arrays must have matching lengths.")

    font_path = resolve_font_path(font_query, bold, config_path.parent)
    font = ImageFont.truetype(font_path, font_size)
    ascent, descent = font.getmetrics()
    reveal_prefixes = build_reveal_prefixes(text, count_newlines_in_timing)

    if reveal_prefixes:
        if show_first_char_on_first_frame:
            typing_duration = max(0.0, (len(reveal_prefixes) - 1) / typing_cps)
        else:
            typing_duration = len(reveal_prefixes) / typing_cps
    else:
        typing_duration = 0.0
    total_duration = typing_duration + hold_seconds
    frame_count = max(1, math.ceil(total_duration * fps))

    def frame_renderer(frame_index: int) -> Image.Image:
        elapsed_seconds = frame_index / fps
        visible_prefix, typing_finished, hold_elapsed = reveal_prefix_for_time(
            elapsed_seconds=elapsed_seconds,
            reveal_prefixes=reveal_prefixes,
            typing_cps=typing_cps,
            show_first_char_on_first_frame=show_first_char_on_first_frame,
        )

        if typing_finished:
            cursor_visible = cursor_visible_after_typing(
                hold_elapsed=hold_elapsed,
                blink_period=cursor_blink_period,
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
            width=width,
            height=height,
            background_color=background_color,
            line_spacing=line_spacing,
            cursor_color=cursor_color,
            cursor_width=cursor_width,
            horizontal_padding=horizontal_padding,
        )

    encode_video(
        frame_count=frame_count,
        frame_renderer=frame_renderer,
        width=width,
        height=height,
        fps=fps,
        output_path=output_path,
    )
    print(f"Wrote {output_path}")


if __name__ == "__main__":
    main()

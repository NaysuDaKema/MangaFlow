"""Rendering: fitting, wrapping, hyphenation, erase + typeset guard rails."""

from __future__ import annotations

import numpy as np
import pytest
from PIL import Image, ImageDraw

from worker.stages import render
from worker.stages.detect import Block

RU_LONG = "Ты серьёзно думаешь, что сможешь остановить меня такой слабой атакой, ничтожный человек?"


@pytest.fixture(scope="module")
def font_path() -> str:
    return render.resolved_font_path()


def test_font_has_cyrillic_glyphs(font_path: str) -> None:
    assert render.supports_cyrillic(font_path)
    font = render.load_font(24, font_path)
    draw = ImageDraw.Draw(Image.new("L", (1, 1)))
    width = draw.textbbox((0, 0), "Я", font=font)[2]
    assert width > 0


def test_fit_text_never_overflows_the_box() -> None:
    layout = render.fit_text(RU_LONG, 200, 140)
    assert layout.font_size >= render.MIN_FONT_SIZE
    assert layout.lines
    assert layout.width <= 200 and layout.height <= 140
    assert not layout.truncated


def test_fit_text_prefers_larger_fonts_in_larger_boxes() -> None:
    small = render.fit_text("Привет", 60, 40)
    large = render.fit_text("Привет", 300, 200)
    assert large.font_size > small.font_size >= render.MIN_FONT_SIZE


def test_hyphenation_breaks_long_words_within_the_box() -> None:
    font = render.load_font(14)
    draw = ImageDraw.Draw(Image.new("L", (1, 1)))
    lines = render.wrap_text("приветствую", font, 40, draw)
    assert len(lines) >= 2
    assert all(line.endswith("-") for line in lines[:-1])
    assert all(draw.textbbox((0, 0), line, font=font)[2] <= 40 for line in lines)

    layout = render.fit_text("Электроэнергия", 46, 200)
    assert layout.lines
    assert all(line.endswith("-") or index == len(layout.lines) - 1 for index, line in enumerate(layout.lines))


def test_min_font_floor_and_truncation_warning() -> None:
    block = Block(id=0, bbox=[10, 10, 120, 14])
    block.ensure_polygon()
    block.translated_text = "приветствую мир как дела сегодня вечером"
    page = Image.new("RGB", (200, 200), (255, 255, 255))
    result = render.render_page(page, [block], mode="replace", expand_ratio=0.0, feather=0)
    assert block.font_size is None or block.font_size >= render.MIN_FONT_SIZE
    assert any("truncated" in warning or "does not fit" in warning for warning in result.warnings)


def test_render_replaces_text_inside_the_block_only(synthetic_page: Image.Image) -> None:
    block = Block(id=3, bbox=[120, 120, 260, 190])
    block.ensure_polygon()
    block.translated_text = RU_LONG
    before = np.asarray(synthetic_page.convert("RGB"), dtype=np.int16)

    result = render.render_page(synthetic_page, [block], mode="replace", expand_ratio=0.0, feather=0)
    after = np.asarray(result.image.convert("RGB"), dtype=np.int16)

    assert result.rendered_blocks == 1
    assert block.font_size is not None and block.font_size >= render.MIN_FONT_SIZE
    assert result.font_sizes == [block.font_size]

    drawn = result.drawn[block.id]
    assert drawn[0] >= 120 and drawn[1] >= 120
    assert drawn[2] <= 380 and drawn[3] <= 310, "text must stay inside the block bbox"

    changed = np.any(before != after, axis=2)
    assert changed[120:310, 120:380].sum() > 300, "the translation must actually be drawn"
    outside = changed.copy()
    # ``ImageDraw.polygon`` treats the far corner as inclusive, so the erase mask
    # also covers the x1/y1 pixel row and column: allow that one-pixel border.
    outside[120:311, 120:381] = False
    assert outside.sum() == 0, "nothing may be drawn outside the block bbox"


def test_render_keeps_the_neighbourhood_intact_with_feathering(synthetic_page: Image.Image) -> None:
    block = Block(id=1, bbox=[150, 150, 220, 160])
    block.ensure_polygon()
    block.translated_text = "Привет, мир! Как дела?"

    result = render.render_page(synthetic_page, [block], mode="replace")
    after = np.asarray(result.image.convert("RGB"), dtype=np.int16)
    before = np.asarray(synthetic_page.convert("RGB"), dtype=np.int16)
    changed = np.any(before != after, axis=2)

    far = changed.copy()
    far[130:330, 130:390] = False  # 20 px ring around the block
    assert far.sum() == 0


def test_contrast_choice_follows_the_background() -> None:
    assert render.contrast_color((255, 255, 255)) == (0, 0, 0)
    assert render.contrast_color((10, 10, 10)) == (255, 255, 255)
    assert render.luminance((255, 255, 255)) == pytest.approx(255.0)


def test_thin_wide_block_is_fully_erased() -> None:
    """Regression: a narrow mask must not stay translucent (grey ghost text)."""
    page = Image.new("RGB", (600, 200), (255, 255, 255))
    ImageDraw.Draw(page).text((40, 90), "ELEKTROENERGIYA", font=render.load_font(15), fill=(20, 20, 20))
    block = Block(id=0, bbox=[30, 80, 320, 30])
    block.ensure_polygon()
    block.text_box = [38, 88, 190, 14]  # a 190x14 lettering box: thin and wide

    mask = render.block_mask(page.size, block, expand=2.0, polygon=block.mask_polygon())
    erased = render.erase_block(page, mask, (255, 255, 255), feather=3)
    after = np.asarray(erased.convert("L"), dtype=np.int16)
    box = block.text_box
    inner = after[box[1] : box[1] + box[3], box[0] : box[0] + box[2]]
    assert int(inner.min()) >= 250, "the erased lettering box must be fully opaque white"
    assert (
        int(
            (
                np.asarray(page.convert("L"), dtype=np.int16)[box[1] : box[1] + box[3], box[0] : box[0] + box[2]] < 200
            ).sum()
        )
        > 50
    )


def test_overlay_mode_keeps_the_original_lettering(synthetic_page: Image.Image) -> None:
    block = Block(id=0, bbox=[120, 120, 240, 170])
    block.ensure_polygon()
    block.translated_text = "Привет"

    result = render.render_page(synthetic_page, [block], mode="overlay", expand_ratio=0.0, feather=0)
    after = np.asarray(result.image.convert("RGB"), dtype=np.int16)
    before = np.asarray(synthetic_page.convert("RGB"), dtype=np.int16)
    assert np.any(before != after)
    # the page background far away is untouched in both modes
    assert np.array_equal(after[:60, :60], before[:60, :60])


def test_unknown_render_mode_falls_back_with_a_warning(synthetic_page: Image.Image) -> None:
    block = Block(id=0, bbox=[120, 120, 200, 120])
    block.ensure_polygon()
    block.translated_text = "Тест"
    result = render.render_page(synthetic_page, [block], mode="glitter")
    assert any("render_mode" in warning for warning in result.warnings)


def test_empty_translation_is_skipped(synthetic_page: Image.Image) -> None:
    before = np.asarray(synthetic_page.convert("RGB"), dtype=np.int16)
    block = Block(id=0, bbox=[120, 120, 200, 120])
    block.ensure_polygon()
    result = render.render_page(synthetic_page, [block], mode="replace")
    after = np.asarray(result.image.convert("RGB"), dtype=np.int16)
    assert result.rendered_blocks == 0
    assert np.array_equal(before, after)


def test_rotated_block_still_fits_inside_the_bbox(synthetic_page: Image.Image) -> None:
    block = Block(id=0, bbox=[120, 120, 220, 150], angle=12.0)
    block.ensure_polygon()
    block.translated_text = "Наклонный текст"
    result = render.render_page(synthetic_page, [block], mode="replace", expand_ratio=0.0, feather=0)
    drawn = result.drawn[block.id]
    assert drawn[0] >= 120 and drawn[1] >= 120
    assert drawn[2] <= 340 and drawn[3] <= 270

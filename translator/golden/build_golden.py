"""Deterministic generator for the golden set (``translator/golden/``).

The golden pages are **synthetic**: drawn with Pillow from the ``PAGES`` spec
below, because the project cannot ship licensed manga scans and a golden set has
to be reproducible byte-for-byte in CI.  Every page is built from a fixed spec
(no randomness except a seeded noise field), so re-running this script on any
machine with Pillow produces the same PNGs.

Per page it writes three files:

``<id>.png``          the page image (the source text is also embedded in the PNG
                      ``tEXt`` chunk ``mangaflow:golden`` for traceability),
``<id>.boxes.json``   ground truth: balloon bboxes (+ polygons), source text and
                      the Russian reference per block,
``<id>.ref.ru.txt``   the same Russian reference as ``<index>\\t<text>`` lines
                      (the human-readable translation reference).

Coverage (validated by ``worker.golden``):

===================  =====  ==================================================
``ja_vertical``        3    vertical Japanese with furigana/ruby above kanji
``ko_webtoon``         3    Korean webtoon panels, coloured background
``zh_manhua``          2    Chinese manhua, horizontal dialogue
``sfx``                2    large onomatopoeia over artwork/pattern
``horizontal``         1    horizontal Japanese text
``complex_background`` 1    photo-like noisy background for inpainting
===================  =====  ==================================================

Usage::

    python golden/build_golden.py            # write/refresh translator/golden/
    python golden/build_golden.py --check    # verify the checked-in set is current
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageFont, PngImagePlugin

ROOT = Path(__file__).resolve().parents[1]
GOLDEN_DIR = Path(__file__).resolve().parent

PAGE_SIZE = (720, 1040)
NOISE_SEED = 20261224
META_KEY = "mangaflow:golden"

FONT_CANDIDATES: dict[str, tuple[str, ...]] = {
    "ja": (
        r"C:\Windows\Fonts\msgothic.ttc",
        r"C:\Windows\Fonts\YuGothR.ttc",
        r"C:\Windows\Fonts\meiryo.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/fonts-japanese-gothic.ttf",
        "/System/Library/Fonts/ヒラギノ角ゴシック W3.ttc",
    ),
    "ko": (
        r"C:\Windows\Fonts\malgun.ttf",
        r"C:\Windows\Fonts\gulim.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
        "/System/Library/Fonts/AppleSDGothicNeo.ttc",
    ),
    "zh": (
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simsun.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/arphic/uming.ttc",
    ),
    "latin": (
        r"C:\Windows\Fonts\arial.ttf",
        r"C:\Windows\Fonts\segoeui.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
    ),
}


@dataclass
class BlockSpec:
    """One golden block: geometry, source text and Russian reference."""

    bbox: tuple[int, int, int, int]
    source: str
    ref_ru: str
    style: str = "vertical"  # vertical | horizontal | sfx
    furigana: dict[str, str] = field(default_factory=dict)
    bubble: bool = True


@dataclass
class PageSpec:
    page_id: str
    lang: str
    category: str
    background: str
    blocks: list[BlockSpec]


# ---------------------------------------------------------------------------
# page specs
# ---------------------------------------------------------------------------
PAGES: tuple[PageSpec, ...] = (
    PageSpec(
        "g01_ja_vertical",
        "ja",
        "ja_vertical",
        "white",
        [
            BlockSpec((70, 80, 210, 300), "おはよう", "Доброе утро"),
            BlockSpec(
                (330, 90, 300, 340),
                "今日はいい天気だね",
                "Сегодня хорошая погода, да?",
                furigana={"今": "きょ", "日": "う", "天": "てん", "気": "き"},
            ),
            BlockSpec(
                (80, 470, 260, 300),
                "学校に行こう",
                "Пойдём в школу",
                furigana={"学": "がっ", "校": "こう", "行": "い"},
            ),
            BlockSpec((400, 520, 250, 260), "またあとで", "Ещё увидимся"),
        ],
    ),
    PageSpec(
        "g02_ja_vertical",
        "ja",
        "ja_vertical",
        "white",
        [
            BlockSpec((90, 70, 220, 250), "待ってよ！", "Подожди же!"),
            BlockSpec(
                (360, 110, 280, 300),
                "君の名前は？",
                "Как тебя зовут?",
                furigana={"君": "きみ", "名": "な", "前": "まえ"},
            ),
            BlockSpec(
                (120, 430, 300, 320),
                "私はアリスだ",
                "Я Алиса",
                furigana={"私": "わたし"},
            ),
            BlockSpec((460, 520, 210, 240), "よろしく", "Приятно познакомиться"),
        ],
    ),
    PageSpec(
        "g03_ja_vertical",
        "ja",
        "ja_vertical",
        "white",
        [
            BlockSpec(
                (80, 80, 280, 330),
                "この街は静かだ",
                "Этот город тихий",
                furigana={"街": "まち", "静": "しず"},
            ),
            BlockSpec(
                (400, 120, 250, 300),
                "夜が来る",
                "Наступает ночь",
                furigana={"夜": "よる", "来": "く"},
            ),
            BlockSpec(
                (110, 500, 280, 300),
                "気をつけて",
                "Будь осторожен",
                furigana={"気": "き"},
            ),
            BlockSpec((430, 560, 220, 240), "さようなら", "До свидания"),
        ],
    ),
    PageSpec(
        "g04_ko_webtoon",
        "ko",
        "ko_webtoon",
        "webtoon",
        [
            BlockSpec((70, 90, 280, 130), "안녕하세요", "Здравствуйте", style="horizontal"),
            BlockSpec((380, 110, 280, 150), "오늘 날씨가 좋네요", "Сегодня хорошая погода", style="horizontal"),
            BlockSpec((80, 430, 300, 140), "우리 같이 가요", "Пойдём вместе", style="horizontal"),
            BlockSpec((400, 470, 260, 130), "좋아요", "Хорошо", style="horizontal"),
        ],
    ),
    PageSpec(
        "g05_ko_webtoon",
        "ko",
        "ko_webtoon",
        "webtoon",
        [
            BlockSpec((70, 80, 250, 130), "기다려!", "Подожди!", style="horizontal"),
            BlockSpec((360, 120, 300, 140), "네 이름이 뭐야?", "Как тебя зовут?", style="horizontal"),
            BlockSpec((90, 450, 320, 140), "나는 지수야", "Я Чису", style="horizontal"),
            BlockSpec((420, 500, 240, 130), "반가워", "Рада познакомиться", style="horizontal"),
        ],
    ),
    PageSpec(
        "g06_ko_webtoon",
        "ko",
        "ko_webtoon",
        "webtoon",
        [
            BlockSpec((80, 100, 300, 130), "이 도시는 조용해", "Этот город тихий", style="horizontal"),
            BlockSpec((390, 130, 260, 130), "밤이 온다", "Наступает ночь", style="horizontal"),
            BlockSpec((100, 460, 280, 130), "조심해", "Будь осторожен", style="horizontal"),
            BlockSpec((410, 520, 250, 130), "곧 만나", "Скоро увидимся", style="horizontal"),
        ],
    ),
    PageSpec(
        "g07_zh_manhua",
        "zh",
        "zh_manhua",
        "white",
        [
            BlockSpec((70, 90, 230, 140), "早上好", "Доброе утро", style="horizontal"),
            BlockSpec((350, 120, 300, 150), "今天天气很好", "Сегодня отличная погода", style="horizontal"),
            BlockSpec((90, 440, 300, 150), "我们去学校吧", "Пойдём в школу", style="horizontal"),
            BlockSpec((420, 490, 230, 140), "等一下", "Подожди немного", style="horizontal"),
        ],
    ),
    PageSpec(
        "g08_zh_manhua",
        "zh",
        "zh_manhua",
        "white",
        [
            BlockSpec((80, 80, 250, 150), "你叫什么名字？", "Как тебя зовут?", style="horizontal"),
            BlockSpec((370, 130, 250, 140), "我叫小明", "Меня зовут Сяо Мин", style="horizontal"),
            BlockSpec((110, 460, 300, 150), "很高兴认识你", "Очень приятно познакомиться", style="horizontal"),
            BlockSpec((440, 520, 210, 130), "再见", "До свидания", style="horizontal"),
        ],
    ),
    PageSpec(
        "g09_sfx_on_art",
        "ja",
        "sfx",
        "artwork",
        [
            # Display lettering sits on a white "flash" plate over the artwork --
            # the ordinary way manga prints SFX, and the plate outline is what
            # gives a bubble detector a reliable boundary.
            BlockSpec((120, 180, 470, 200), "ドドド", "Дододо", style="sfx"),
            BlockSpec((90, 620, 500, 190), "ザワザワ", "Зава-зава", style="sfx"),
        ],
    ),
    PageSpec(
        "g10_sfx_on_art",
        "ja",
        "sfx",
        "artwork",
        [
            BlockSpec((150, 220, 420, 210), "ゴゴゴ", "Гогого", style="sfx"),
            BlockSpec((110, 650, 460, 200), "バキッ", "Баки!", style="sfx"),
        ],
    ),
    PageSpec(
        "g11_ja_horizontal",
        "ja",
        "horizontal",
        "white",
        [
            BlockSpec(
                (80, 140, 560, 160),
                "こちらへ来てください",
                "Пожалуйста, идите сюда",
                style="horizontal",
                furigana={"来": "き"},
            ),
            BlockSpec((90, 460, 540, 170), "手紙を読んで", "Прочитай письмо", style="horizontal"),
            BlockSpec((120, 760, 500, 160), "ありがとう", "Спасибо", style="horizontal"),
        ],
    ),
    PageSpec(
        "g12_complex_background",
        "ja",
        "complex_background",
        "complex",
        [
            BlockSpec(
                (70, 120, 280, 300),
                "ここはどこだ",
                "Где это я",
                furigana={"何": "どこ"},
            ),
            BlockSpec(
                (390, 180, 270, 290),
                "誰かいるのか",
                "Здесь есть кто-нибудь?",
                furigana={"誰": "だれ"},
            ),
            BlockSpec((110, 620, 320, 300), "返事をしてくれ", "Ответь же мне"),
        ],
    ),
)

REQUIRED_COVERAGE: dict[str, int] = {
    "ja_vertical": 3,
    "ko_webtoon": 3,
    "zh_manhua": 2,
    "sfx": 2,
    "horizontal": 1,
    "complex_background": 1,
}


# ---------------------------------------------------------------------------
# fonts
# ---------------------------------------------------------------------------
_FONT_CACHE: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}


def font_path_for(lang: str) -> str | None:
    for candidate in FONT_CANDIDATES.get(lang, ()):  # explicit platform fonts
        if Path(candidate).is_file():
            return candidate
    for candidate in FONT_CANDIDATES["latin"]:
        if Path(candidate).is_file():
            return candidate
    return None


def load_font(lang: str, size: int) -> ImageFont.FreeTypeFont:
    key = (lang, int(size))
    cached = _FONT_CACHE.get(key)
    if cached is not None:
        return cached
    path = font_path_for(lang)
    if path:
        try:
            font = ImageFont.truetype(path, int(size))
        except OSError:  # pragma: no cover - broken font file
            font = ImageFont.load_default(size=int(size))
    else:  # pragma: no cover - exotic host
        font = ImageFont.load_default(size=int(size))
    _FONT_CACHE[key] = font
    return font


def measure(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont) -> tuple[int, int]:
    x0, y0, x1, y1 = draw.textbbox((0, 0), text, font=font)
    return max(0, x1 - x0), max(0, y1 - y0)


# ---------------------------------------------------------------------------
# backgrounds
# ---------------------------------------------------------------------------
def _gradient(size: tuple[int, int], top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    width, height = size
    image = Image.new("RGB", size, top)
    draw = ImageDraw.Draw(image)
    for y in range(height):
        ratio = y / max(1, height - 1)
        color = tuple(int(top[index] + (bottom[index] - top[index]) * ratio) for index in range(3))
        draw.line([(0, y), (width, y)], fill=color)
    return image


def _noise(image: Image.Image, *, amount: int = 10) -> Image.Image:
    """Deterministic, compressible grain: a small tile scaled up (NEAREST).

    Per-pixel noise would triple the PNG size of the golden set; a coarse tile
    reads as photographic grain while still compressing to a few tens of KB.
    """
    width, height = image.size
    tile_w, tile_h = max(8, width // 6), max(8, height // 6)
    tile = Image.new("L", (tile_w, tile_h), 128)
    pixels = tile.load()
    state = NOISE_SEED
    for y in range(tile_h):
        for x in range(tile_w):
            state = (1103515245 * state + 12345) & 0x7FFFFFFF
            pixels[x, y] = 128 + ((state % (2 * amount + 1)) - amount)
    grain = tile.resize((width, height), Image.NEAREST).filter(ImageFilter.GaussianBlur(2))
    channels = [Image.blend(image.getchannel(index), grain, 0.30) for index in range(3)]
    return Image.merge("RGB", channels)


def make_background(kind: str, size: tuple[int, int]) -> Image.Image:
    if kind == "webtoon":
        return _gradient(size, (232, 240, 254), (196, 214, 240))
    if kind == "artwork":
        # Tone-based background art (soft shapes + grain), like a screentoned
        # manga panel -- deliberately *not* thin wireframe lines, which are not
        # artwork but a stroke detector's nightmare.
        image = _gradient(size, (240, 242, 236), (202, 210, 206))
        draw = ImageDraw.Draw(image)
        for index in range(12):
            radius = 120 + index * 34
            cx = (index * 137) % size[0]
            cy = (index * 211) % size[1]
            tone = 206 + (index % 4) * 12
            draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=(tone, tone + 4, tone - 4))
        image = image.filter(ImageFilter.GaussianBlur(24))
        return _noise(image, amount=8)
    if kind == "complex":
        image = _gradient(size, (74, 92, 110), (18, 24, 32))
        draw = ImageDraw.Draw(image)
        for index in range(18):
            x = (index * 97) % size[0]
            y = (index * 151) % size[1]
            radius = 30 + (index * 13) % 90
            draw.ellipse((x, y, x + radius, y + radius), fill=(40 + index * 4, 60 + index * 3, 80 + index * 2))
        image = image.filter(ImageFilter.GaussianBlur(6))
        return _noise(image, amount=6)
    return Image.new("RGB", size, (252, 252, 250))


# ---------------------------------------------------------------------------
# text drawing
# ---------------------------------------------------------------------------
@dataclass
class DrawnText:
    bbox: tuple[int, int, int, int]
    polygon: list[list[int]]


def _ink_bounds(
    x0: int,
    y0: int,
    width: int,
    height: int,
    pad: int = 6,
    page: tuple[int, int] = PAGE_SIZE,
) -> tuple[int, int, int, int]:
    left = max(0, x0 - pad)
    top = max(0, y0 - pad)
    right = min(page[0], x0 + width + pad)
    bottom = min(page[1], y0 + height + pad)
    return left, top, max(2, right - left), max(2, bottom - top)


def draw_vertical(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    text: str,
    lang: str,
    furigana: dict[str, str] | None = None,
) -> DrawnText:
    """Vertical Japanese: columns right-to-left, ruby to the right of the kanji."""
    x, y, width, height = box
    ruby = furigana or {}
    size = 34
    while size > 14:
        cell = int(size * 1.28)
        ruby_cell = int(size * 0.62) if ruby else 0
        per_column = max(1, height // cell)
        columns = [text[index : index + per_column] for index in range(0, len(text), per_column)]
        needed_w = len(columns) * (cell + ruby_cell)
        if needed_w <= width and len(columns[0]) * cell <= height:
            break
        size -= 2
    font = load_font(lang, size)
    ruby_font = load_font(lang, max(8, int(size * 0.45)))
    cell = int(size * 1.28)
    ruby_cell = int(size * 0.62) if ruby else 0
    per_column = max(1, height // cell)
    columns = [text[index : index + per_column] for index in range(0, len(text), per_column)]
    total_w = len(columns) * (cell + ruby_cell)
    cursor_x = x + max(0, (width - total_w) // 2)
    top = y + max(0, (height - per_column * cell) // 2)
    for column in columns:
        column_x = cursor_x + cell + ruby_cell - size
        cursor_y = top
        for char in column:
            draw.text((column_x, cursor_y), char, font=font, fill=(18, 18, 18))
            if char in ruby:
                draw.text((column_x + size + 1, cursor_y + 2), ruby[char], font=ruby_font, fill=(60, 60, 60))
            cursor_y += cell
        cursor_x += cell + ruby_cell
    return DrawnText(
        bbox=_ink_bounds(x, top, total_w, per_column * cell),
        polygon=[[x, y], [x + width, y], [x + width, y + height], [x, y + height]],
    )


def draw_horizontal(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    text: str,
    lang: str,
    furigana: dict[str, str] | None = None,
) -> DrawnText:
    """Horizontal text, shrunk until it fits the box."""
    x, y, width, height = box
    size = 40
    while size > 14:
        font = load_font(lang, size)
        text_w, text_h = measure(draw, text, font)
        if text_w <= width - 16 and text_h <= height - 12:
            break
        size -= 2
    font = load_font(lang, size)
    text_w, text_h = measure(draw, text, font)
    origin = (x + max(0, (width - text_w) // 2), y + max(0, (height - text_h) // 2))
    draw.text(origin, text, font=font, fill=(18, 18, 18))
    if furigana:
        ruby_font = load_font(lang, max(8, int(size * 0.4)))
        draw.text((origin[0], origin[1] - int(size * 0.5)), " ".join(furigana.values()), font=ruby_font, fill=(70, 70, 70))
    return DrawnText(
        bbox=_ink_bounds(origin[0], origin[1], text_w, text_h),
        polygon=[[x, y], [x + width, y], [x + width, y + height], [x, y + height]],
    )


def draw_sfx(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], text: str, lang: str) -> DrawnText:
    """Large onomatopoeia drawn straight onto the artwork (no bubble).

    Manga lettering for sound effects is normally white with a heavy black
    outline; that outline is also what lets a detector stop growing the box.
    """
    x, y, width, height = box
    size = 72
    while size > 24:
        font = load_font(lang, size)
        text_w, text_h = measure(draw, text, font)
        if text_w <= width and text_h <= height:
            break
        size -= 4
    font = load_font(lang, size)
    text_w, text_h = measure(draw, text, font)
    origin = (x + max(0, (width - text_w) // 2), y + max(0, (height - text_h) // 2))
    for offset in ((4, 4), (3, 3), (2, 2)):
        draw.text((origin[0] + offset[0], origin[1] + offset[1]), text, font=font, fill=(250, 250, 250))
    draw.text(origin, text, font=font, fill=(16, 16, 16))
    return DrawnText(
        bbox=_ink_bounds(origin[0], origin[1], text_w, text_h, pad=4),
        polygon=[[x, y], [x + width, y], [x + width, y + height], [x, y + height]],
    )


def draw_block(image: Image.Image, block: BlockSpec, lang: str) -> dict[str, Any]:
    draw = ImageDraw.Draw(image)
    x, y, width, height = block.bbox
    if block.bubble:
        draw.rounded_rectangle(
            (x, y, x + width, y + height),
            radius=26,
            fill=(255, 255, 255),
            outline=(30, 30, 30),
            width=4,
        )
        inner = (x + 16, y + 14, width - 32, height - 28)
        # Bubble detection: the reference box of a speech balloon is the balloon
        # itself (that is what the YOLOv8 bubble detector and the lite detector
        # both report), not the tight ink extent of the lettering.
        reference_bbox = (x, y, width, height)
    else:
        inner = (x, y, width, height)
        reference_bbox = None
    if block.style == "vertical":
        drawn = draw_vertical(draw, inner, block.source, lang, block.furigana)
    elif block.style == "sfx":
        drawn = draw_sfx(draw, inner, block.source, lang)
    else:
        drawn = draw_horizontal(draw, inner, block.source, lang, block.furigana)
    bbox = reference_bbox if reference_bbox is not None else drawn.bbox
    return {
        "bbox": list(bbox),
        "text_bbox": list(drawn.bbox),
        "polygon": drawn.polygon,
        "source_text": block.source,
        "ref_ru": block.ref_ru,
        "kind": "sfx" if block.style == "sfx" else "bubble",
        "style": block.style,
    }


# ---------------------------------------------------------------------------
# page writing
# ---------------------------------------------------------------------------
def build_page(spec: PageSpec) -> tuple[Image.Image, dict[str, Any]]:
    image = make_background(spec.background, PAGE_SIZE)
    blocks = [draw_block(image, block, spec.lang) for block in spec.blocks]
    for index, block in enumerate(blocks):
        block["id"] = index
    document = {
        "page_id": spec.page_id,
        "file": f"{spec.page_id}.png",
        "lang": spec.lang,
        "category": spec.category,
        "background": spec.background,
        "width": PAGE_SIZE[0],
        "height": PAGE_SIZE[1],
        "synthetic": True,
        "generator": "golden/build_golden.py",
        "blocks": blocks,
    }
    return image, document


def write_page(spec: PageSpec, out_dir: Path) -> Path:
    image, document = build_page(spec)
    png_path = out_dir / f"{spec.page_id}.png"
    meta = PngImagePlugin.PngInfo()
    meta.add_itxt(META_KEY, json.dumps(document, ensure_ascii=False, sort_keys=True))
    image.save(png_path, format="PNG", optimize=True, pnginfo=meta)

    (out_dir / f"{spec.page_id}.boxes.json").write_text(
        json.dumps(document, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    lines = [
        f"# {spec.page_id} -- эталонный русский перевод (lang={spec.lang}, category={spec.category})",
        "# формат строки: <id блока><TAB><текст>",
    ]
    for block in document["blocks"]:
        lines.append(f"{block['id']}\t{block['ref_ru']}")
    (out_dir / f"{spec.page_id}.ref.ru.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return png_path


def coverage() -> dict[str, int]:
    counts: dict[str, int] = {}
    for spec in PAGES:
        counts[spec.category] = counts.get(spec.category, 0) + 1
    return counts


def write_manifest(out_dir: Path) -> Path:
    manifest = {
        "generator": "golden/build_golden.py",
        "synthetic": True,
        "page_size": list(PAGE_SIZE),
        "pages": [
            {
                "page_id": spec.page_id,
                "file": f"{spec.page_id}.png",
                "lang": spec.lang,
                "category": spec.category,
                "blocks": len(spec.blocks),
            }
            for spec in PAGES
        ],
        "coverage": coverage(),
        "required_coverage": REQUIRED_COVERAGE,
    }
    path = out_dir / "manifest.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default=str(GOLDEN_DIR), help="output directory (default: translator/golden)")
    parser.add_argument("--check", action="store_true", help="only verify that the checked-in set is complete")
    args = parser.parse_args(argv)

    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    if args.check:
        missing = [
            name
            for spec in PAGES
            for name in (f"{spec.page_id}.png", f"{spec.page_id}.boxes.json", f"{spec.page_id}.ref.ru.txt")
            if not (out_dir / name).is_file()
        ]
        if missing:
            print(f"golden set incomplete, missing: {', '.join(missing)}", file=sys.stderr)
            return 1
        print(f"golden set OK: {len(PAGES)} pages in {out_dir}")
        return 0

    fonts = {lang: font_path_for(lang) for lang in ("ja", "ko", "zh", "latin")}
    for lang, path in fonts.items():
        if not path:
            print(f"warning: no {lang} font found; falling back to Pillow's default font", file=sys.stderr)

    for spec in PAGES:
        path = write_page(spec, out_dir)
        print(f"wrote {path.name} ({spec.category}, {len(spec.blocks)} blocks)")
    manifest = write_manifest(out_dir)
    print(f"wrote {manifest.name}: {len(PAGES)} pages, coverage={coverage()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

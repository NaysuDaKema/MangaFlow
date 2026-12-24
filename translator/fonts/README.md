# fonts/

Drop a **Cyrillic-capable TTF/OTF** here so translated text can be typeset.

Recommended:

| Font | Source | Notes |
|---|---|---|
| `NotoSans-Regular.ttf` | https://fonts.google.com/noto/specimen/Noto+Sans | default in `MANGAFLOW_FONT_PATH`, wide script coverage |
| `DejaVuSans.ttf` | https://dejavu-fonts.github.io/ | already present on most Linux images |
| `NotoSansCJK-Regular.ttc` | Google Noto CJK | only needed if you typeset CJK text |

```bash
# example
curl -L -o translator/fonts/NotoSans-Regular.ttf \
  "https://github.com/notofonts/noto-fonts/raw/main/hinted/ttf/NotoSans/NotoSans-Regular.ttf"
```

Set the file in `.env` (it is resolved relative to `translator/`):

```
MANGAFLOW_FONT_PATH=fonts/NotoSans-Regular.ttf
```

## Fallback order (worker/stages/render.py)

1. `font_path` argument,
2. `MANGAFLOW_FONT_PATH`,
3. any `*.ttf` / `*.otf` / `*.ttc` in this directory (sorted),
4. matplotlib's bundled `DejaVuSans.ttf` (when matplotlib is installed),
5. Pillow's bundled `DejaVuSans.ttf` (older wheels),
6. platform fonts: `C:\Windows\Fonts\{NotoSans,segoeui,arial,verdana,tahoma,calibri}.ttf`,
   `/usr/share/fonts/truetype/{dejavu,noto,liberation}/...`, macOS `/System/Library/Fonts/...`,
7. system font names resolved by fontconfig (`DejaVuSans.ttf`, `NotoSans-Regular.ttf`, `Arial.ttf`).

Every candidate is verified to really contain Cyrillic glyphs (the glyph is
compared against the font's `.notdef` glyph), so a Latin-only font is never
picked silently.

If nothing is found, `resolved_font_path()` raises

```
FontResolutionError: no Cyrillic-capable TTF found. Drop a font such as
NotoSans-Regular.ttf or DejaVuSans.ttf into <translator>/fonts and/or set
MANGAFLOW_FONT_PATH. Tried: ...
```

The pipeline turns that into a warning and returns the page with the original
lettering instead of failing the request; `GET /health` lists the fonts that
were found.

> Do not commit licensed fonts to the repository; add the file locally or mount
> it into the container (`-v ./my-fonts:/app/fonts`).

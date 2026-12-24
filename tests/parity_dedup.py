"""Кросс-языковая проверка дедупликации: Python-эталон против Rust-порта.

Зачем: пороги 0.92/0.72 калибровались под Python-реализацию. Если порт на Rust
считает иначе, слияния молча поедут — часть пар начнёт сливаться автоматически
там, где раньше уходила на ручную проверку. Тест сравнивает обе реализации на
одних и тех же парах и падает при расхождении больше 1e-9.

Запуск:
    # 1) получить вывод Rust
    cargo run -q -p mf-dedup --example parity > /tmp/rust.json
    # 2) сверить
    python tests/parity_dedup.py /tmp/rust.json     # exit 0 — совпало
    python tests/parity_dedup.py                    # просто печатает эталон
"""

from __future__ import annotations

import json
import pathlib
import sys

# Без этого на Windows stdout в cp1251 падает на «café».
sys.stdout.reconfigure(encoding="utf-8")

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.services.dedup import (  # noqa: E402
    TitleMeta,
    normalize_title,
    score_pair,
    title_similarity,
)

PAIRS: list[tuple[str, str]] = [
    ("Solo Leveling", "Solo Leveling"),
    ("Solo Leveling", "Solo Leveling!"),
    ("Поднятие уровня в одиночку", "поднятие уровня в одиночку"),
    ("café", "cafe"),
    ("カナ", "かな"),
    ("Kage no Jitsuryokusha ni Naritakute!", "Kage no Jitsuryokusha"),
    ("level up solo", "solo level up"),
    ("Berserk", "Berserk"),
    ("One Piece", "Two Piece"),
    ("Na Honjaman Level-Up", "Solo Leveling"),
]

TOLERANCE = 1e-9


def reference() -> list[dict]:
    """Эталонные значения из Python-реализации."""
    out = []
    for index, (left, right) in enumerate(PAIRS):
        left_meta = TitleMeta(
            title_id=f"l{index}", source_id="parity", native_id=f"l{index}", title=left
        )
        right_meta = TitleMeta(
            title_id=f"r{index}", source_id="parity", native_id=f"r{index}", title=right
        )
        score, evidence = score_pair(left_meta, right_meta)
        out.append(
            {
                "left_raw": left,
                "right_raw": right,
                "left_norm": normalize_title(left),
                "right_norm": normalize_title(right),
                "similarity": title_similarity(
                    normalize_title(left), normalize_title(right)
                ),
                "score": score,
                "veto": evidence.get("veto"),
            }
        )
    return out


def compare(rust_path: pathlib.Path) -> int:
    # utf-8-sig: PowerShell'ский Out-File пишет BOM, и обычный utf-8 на нём падает.
    rust = json.loads(rust_path.read_text(encoding="utf-8-sig"))
    py = reference()
    if len(rust) != len(py):
        print(f"РАЗНОЕ ЧИСЛО ПАР: rust={len(rust)} py={len(py)}")
        return 1

    failures = 0
    for index, (r, p) in enumerate(zip(rust, py)):
        problems = []
        if r["left_norm"] != p["left_norm"] or r["right_norm"] != p["right_norm"]:
            problems.append(f"нормализация: rust=({r['left_norm']!r},{r['right_norm']!r}) "
                            f"py=({p['left_norm']!r},{p['right_norm']!r})")
        if abs(r["similarity"] - p["similarity"]) > TOLERANCE:
            problems.append(f"similarity rust={r['similarity']} py={p['similarity']}")
        if abs(r["score"] - p["score"]) > TOLERANCE:
            problems.append(f"score rust={r['score']} py={p['score']}")
        if r.get("veto") != p.get("veto"):
            problems.append(f"veto rust={r.get('veto')} py={p.get('veto')}")

        status = "ok" if not problems else "РАСХОЖДЕНИЕ"
        print(
            f"  [{index}] {r['left_raw']!r} vs {r['right_raw']!r}: "
            f"sim={r['similarity']} score={r['score']} {status}"
        )
        for problem in problems:
            print(f"        {problem}")
            failures += 1

    print()
    if failures:
        print(f"ПРОВАЛ: расхождений {failures} на {len(py)} парах")
        return 1
    print(f"СОВПАДЕНИЕ: все {len(py)} пар идентичны (допуск {TOLERANCE})")
    return 0


def main(argv: list[str]) -> int:
    if len(argv) > 1:
        return compare(pathlib.Path(argv[1]))
    print(json.dumps(reference(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

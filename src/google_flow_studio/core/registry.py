"""Persistent character and style consistency registry."""

from __future__ import annotations

import json
import re
from pathlib import Path

from google_flow_studio.core.fs import atomic_write_text, validate_safe_id
from google_flow_studio.models import CharacterSpec, StyleSpec


def _mention_pattern(character_id: str) -> re.Pattern[str]:
    """Matches exact @character_id tokens without colliding with prefix-sharing IDs."""
    return re.compile(rf"(?<!\w)@{re.escape(character_id)}(?![\w-])")


class AssetRegistry:
    """Stores reusable characters (@id) and style presets across projects."""

    def __init__(self, registry_path: Path) -> None:
        self.registry_path = Path(registry_path).resolve()
        self.registry_path.parent.mkdir(parents=True, exist_ok=True)
        self._characters: dict[str, CharacterSpec] = {}
        self._styles: dict[str, StyleSpec] = {}
        self._load()

    def _load(self) -> None:
        if not self.registry_path.is_file():
            return
        raw = json.loads(self.registry_path.read_text(encoding="utf-8"))
        for cid, cdata in raw.get("characters", {}).items():
            self._characters[cid] = CharacterSpec.model_validate(cdata)
        for sname, sdata in raw.get("styles", {}).items():
            self._styles[sname] = StyleSpec.model_validate(sdata)

    def _save(self) -> None:
        payload = {
            "characters": {k: v.model_dump() for k, v in self._characters.items()},
            "styles": {k: v.model_dump() for k, v in self._styles.items()},
        }
        atomic_write_text(
            self.registry_path,
            json.dumps(payload, indent=2, ensure_ascii=False),
        )

    def upsert_character(self, character: CharacterSpec) -> CharacterSpec:
        validate_safe_id(character.id, "character.id")
        self._characters[character.id] = character
        self._save()
        return character

    def get_character(self, character_id: str) -> CharacterSpec | None:
        return self._characters.get(character_id)

    def list_characters(self) -> list[CharacterSpec]:
        return list(self._characters.values())

    def upsert_style(self, style: StyleSpec) -> StyleSpec:
        validate_safe_id(style.name, "style.name")
        self._styles[style.name] = style
        self._save()
        return style

    def get_style(self, style_name: str) -> StyleSpec | None:
        return self._styles.get(style_name)

    def list_styles(self) -> list[StyleSpec]:
        return list(self._styles.values())

    def expand_prompt(
        self,
        prompt: str,
        style: StyleSpec | None = None,
        character_ids: list[str] | None = None,
    ) -> tuple[str, list[str]]:
        """Injects style prefix and resolves @character descriptions & reference images.

        Uses word-boundary matching sorted by descending ID length so `@li`
        never falsely matches or corrupts `@lisa`.
        """
        parts: list[str] = []
        ref_images: list[str] = []
        seen_refs: set[str] = set()

        if style and style.prompt_prefix.strip():
            parts.append(style.prompt_prefix.strip())

        expanded = prompt.strip()
        seen_ids: list[str] = []
        for cid in character_ids or []:
            if cid not in seen_ids:
                seen_ids.append(cid)

        # Match longest IDs first with strict token boundaries
        for cid in sorted(self._characters.keys(), key=len, reverse=True):
            if _mention_pattern(cid).search(expanded) and cid not in seen_ids:
                seen_ids.append(cid)

        char_notes: list[str] = []
        # Replace mentions longest-first to avoid partial replacement collisions
        for cid in sorted(seen_ids, key=len, reverse=True):
            char = self._characters.get(cid)
            if not char:
                continue
            handle = char.flow_character_handle or f"@{char.id}"
            expanded = _mention_pattern(cid).sub(lambda _m, h=handle: h, expanded)

        for cid in seen_ids:
            char = self._characters.get(cid)
            if not char:
                continue
            handle = char.flow_character_handle or f"@{char.id}"
            char_notes.append(f"{handle} ({char.description})")
            if char.reference_image and Path(char.reference_image).is_file():
                resolved_ref = str(Path(char.reference_image).resolve())
                if resolved_ref not in seen_refs:
                    seen_refs.add(resolved_ref)
                    ref_images.append(resolved_ref)

        if char_notes:
            parts.append("Characters: " + "; ".join(char_notes))

        parts.append(expanded)

        if style and style.negative_hints.strip():
            parts.append(f"Avoid: {style.negative_hints.strip()}")

        return ". ".join(p for p in parts if p), ref_images

"""Deterministic caching and resumable manifest.json store."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from google_flow_studio.core.fs import atomic_write_text
from google_flow_studio.models import ArtifactEntry, ProjectManifest, utc_now_iso


def compute_cache_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


class ManifestStore:
    """Loads, updates, and queries per-project manifest.json for resumable pipelines."""

    def __init__(self, output_dir: Path, project_id: str, title: str = "") -> None:
        self.output_dir = Path(output_dir).resolve()
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.manifest_path = self.output_dir / "manifest.json"
        self.project_id = project_id
        self.title = title
        self.manifest = self._load_or_create()

    def _load_or_create(self) -> ProjectManifest:
        if self.manifest_path.is_file():
            raw = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            manifest = ProjectManifest.model_validate(raw)
            manifest.output_dir = str(self.output_dir)
            if self.title:
                manifest.title = self.title
            return manifest
        return ProjectManifest(
            project_id=self.project_id,
            title=self.title,
            output_dir=str(self.output_dir),
        )

    def get_cached(self, key: str, cache_hash: str) -> ArtifactEntry | None:
        entry = self.manifest.artifacts.get(key)
        if entry is None:
            return None
        if entry.cache_hash != cache_hash:
            return None
        if not Path(entry.path).is_file():
            return None
        return entry

    def record(
        self,
        key: str,
        kind: str,
        cache_hash: str,
        path: Path | str,
        metadata: dict[str, Any] | None = None,
    ) -> ArtifactEntry:
        entry = ArtifactEntry(
            key=key,
            kind=kind,
            cache_hash=cache_hash,
            path=str(Path(path).resolve()),
            metadata=metadata or {},
        )
        self.manifest.artifacts[key] = entry
        self.manifest.updated_at = utc_now_iso()
        self.save()
        return entry

    def set_final_video(self, path: Path | str) -> None:
        self.manifest.final_video = str(Path(path).resolve())
        self.manifest.updated_at = utc_now_iso()
        self.save()

    def save(self) -> Path:
        atomic_write_text(
            self.manifest_path,
            self.manifest.model_dump_json(indent=2),
        )
        return self.manifest_path

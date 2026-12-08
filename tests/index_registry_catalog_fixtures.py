import hashlib
import json


def catalog_bytes(
    *,
    description: str = "Helps review code.",
    skills_root: str = ".",
) -> bytes:
    """Encode a single-skill catalog for index-reader tests."""
    return json.dumps(
        {
            "schema_version": 1,
            "index": {"name": "company-skills"},
            "generated_at": "2026-07-08T18:00:00Z",
            "skills_root": skills_root,
            "skills": [
                {
                    "name": "code-review",
                    "path": "quality/code-review",
                    "skill_file": "quality/code-review/SKILL.md",
                    "description": description,
                },
            ],
        },
        ensure_ascii=False,
        indent=2,
    ).encode()


def catalog_digest(content: bytes) -> str:
    """Calculate the expected digest of the supplied catalog bytes."""
    return f"sha256:{hashlib.sha256(content).hexdigest()}"

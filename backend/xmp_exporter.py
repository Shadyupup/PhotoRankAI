"""
Standard Adobe XMP Sidecar exporter for Lightroom Classic / Camera Raw / Capture One.
Never modifies original RAW or JPEG files; writes non-destructive `.xmp` sidecars.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional
from xml.sax.saxutils import escape


def score_to_star_rating(score: float, pick_status: str = "unflagged", explicit_rating: int = 0) -> int:
    """Map PhotoRank v2 score (0-100) + pick_status into Lightroom 0-5 stars."""
    if explicit_rating and 1 <= explicit_rating <= 5:
        return int(explicit_rating)
    if pick_status == "rejected":
        return 1
    if score >= 88:
        return 5
    if score >= 76:
        return 4
    if score >= 62:
        return 3
    if score >= 45:
        return 2
    return 1


def pick_status_to_label(pick_status: str, flags: List[str]) -> str:
    """Map pick_status / defect flags to Lightroom standard color labels."""
    if pick_status == "picked":
        return "Green"
    if pick_status == "rejected":
        return "Red"
    if any(f in ("eyes_closed", "eye_out_of_focus", "blurry", "utility_image") for f in flags):
        return "Red"
    return ""


def build_xmp_xml(
    rating: int,
    label: str = "",
    description: str = "",
    subjects: Optional[List[str]] = None,
) -> str:
    """Construct a standards-compliant Adobe XMP sidecar XML document."""
    rating = max(0, min(5, int(rating)))
    safe_label = escape(label)
    safe_desc = escape(description)
    subject_items = [escape(s) for s in (subjects or []) if s]

    label_attr = f' xmp:Label="{safe_label}"' if safe_label else ""
    subject_block = ""
    if subject_items:
        lis = "\n".join(f"          <rdf:li>{s}</rdf:li>" for s in subject_items)
        subject_block = f"""
      <dc:subject>
        <rdf:Bag>
{lis}
        </rdf:Bag>
      </dc:subject>"""

    desc_block = ""
    if safe_desc:
        desc_block = f"""
      <dc:description>
        <rdf:Alt>
          <rdf:li xml:lang="x-default">{safe_desc}</rdf:li>
        </rdf:Alt>
      </dc:description>"""

    return f"""<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="PhotoRank AI 2.0">
  <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
    <rdf:Description rdf:about=""
        xmlns:xmp="http://ns.adobe.com/xap/1.0/"
        xmlns:dc="http://purl.org/dc/elements/1.1/"
        xmp:Rating="{rating}"{label_attr}
        xmp:CreatorTool="PhotoRank AI 2.0">{desc_block}{subject_block}
    </rdf:Description>
  </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>
"""


def write_xmp_for_photos(
    photos: List[Dict[str, Any]],
    output_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Write `.xmp` sidecar files either alongside each original image (`output_dir=None`)
    or into a dedicated export directory (`output_dir`).
    """
    written: List[str] = []
    skipped: List[Dict[str, str]] = []

    if output_dir:
        Path(output_dir).mkdir(parents=True, exist_ok=True)

    for photo in photos:
        file_path = photo.get("file_path") or photo.get("filePath")
        name = photo.get("name") or (os.path.basename(file_path) if file_path else None)
        if not file_path and not (output_dir and name):
            skipped.append({"id": str(photo.get("id", "")), "reason": "No file_path"})
            continue

        if output_dir:
            stem = Path(name or file_path).stem
            xmp_path = Path(output_dir) / f"{stem}.xmp"
        else:
            src = Path(file_path)
            if not src.parent.exists():
                skipped.append({"id": str(photo.get("id", "")), "reason": f"Parent dir missing: {src.parent}"})
                continue
            xmp_path = src.with_suffix(".xmp")

        flags = photo.get("flags") or []
        pick_status = photo.get("pick_status") or "unflagged"
        score = float(photo.get("score") or 0.0)
        rating = score_to_star_rating(score, pick_status, int(photo.get("rating") or 0))
        label = pick_status_to_label(pick_status, flags)

        subjects = ["PhotoRankAI"]
        if pick_status == "picked":
            subjects.append("Picked")
        elif pick_status == "rejected":
            subjects.append("Rejected")
        subjects.extend(flags)
        subjects.extend(photo.get("tags") or [])
        # Deduplicate while preserving order
        subjects = list(dict.fromkeys(subjects))

        xml_str = build_xmp_xml(
            rating=rating,
            label=label,
            description=photo.get("reason") or "",
            subjects=subjects,
        )
        xmp_path.write_text(xml_str, encoding="utf-8")
        written.append(str(xmp_path))

    return {
        "written_count": len(written),
        "skipped_count": len(skipped),
        "written_paths": written,
        "skipped": skipped,
    }

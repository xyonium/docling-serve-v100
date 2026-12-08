#!/usr/bin/env python3
r"""Build-time patcher: strip model-added outer LaTeX wrappers in docling.

MinerU2.5-Pro is trained to emit display formulas wrapped in `\[ ... \]`
(see the MinerU2.5-Pro technical report, Formula Recognition). MinerU's own
pipeline normalises this away before rendering, but docling does not:

  * `docling/utils/mineru_utils.py` writes `region.content` straight into
    `FormulaItem.text` (VLM pipeline, `response_format=mineru2`), and
  * `code_formula_vlm_model._post_process()` only strips `<formula>` /
    `<loc_...>` style tokens (standard pipeline formula enrichment).

docling-core then serialises every non-inline FormulaItem as `$${text}$$`, so
the model wrapper ends up nested: `$$\[ ... \]$$`. Markdown stays readable but
HTML/MathML export breaks — latex2mathml emits a literal `<mi>\[</mi>` node
(measured: 12 occurrences over an 8-page arXiv paper).

MinerU 4.3.0 avoids this in `_normalize_pdf_model_list()`:

    elif raw_type == BlockType.EQUATION:
        if equation_content.startswith("\\["): equation_content = equation_content[2:]
        if equation_content.endswith("\\]"):   equation_content = equation_content[:-2]

This patcher applies the same normalisation on the docling side, which is the
correct layer: the fix is independent of the inference backend (vLLM, llama.cpp
or any OpenAI-compatible endpoint), works for both pipelines, and survives
backend image upgrades.

Kept deliberately conservative:
  * only a single outer `\[ ... \]` (or `$$ ... $$`) pair is removed
  * content that still holds a delimiter is left untouched, so multi-formula
    replies are never spliced together
  * `\tag{...}` is preserved (it carries the equation number)
  * code fences are unwrapped only when they span the whole reply

The patcher is idempotent and assertion-guarded: it fails the build loudly if
the upstream anchors move, rather than silently shipping a no-op.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

MARKER = "# [docling-v100 patch:delim]"

HELPER = MARKER + r'''
_DELIM_TRAILING_SPECIALS = ("<|im_end|>", "<|endoftext|>", "<|end_of_text|>", "</doctag>")
_DELIM_FORMULA_RE = re.compile(r"^\s*\\\[(.*)\\\]\s*$", re.S)
_DELIM_DOLLAR_RE = re.compile(r"^\s*\$\$(.*)\$\$\s*$", re.S)
_DELIM_FENCE_RE = re.compile(
    r"^\s*```[A-Za-z0-9_+#.-]*[ \t]*\r?\n(?P<body>.*?)(?:\r?\n)?```\s*$", re.S
)


def _strip_outer_latex_wrapper(text: str) -> str:
    """Drop exactly one layer of a model-added outer wrapper.

    MinerU2.5-Pro wraps display formulas in backslash-bracket delimiters;
    docling-core wraps the FormulaItem text in `$$ ... $$` again, producing a
    nested `$$` + backslash-bracket pair.
    """
    if not text:
        return text
    stripped = text.strip()
    for special in _DELIM_TRAILING_SPECIALS:
        while stripped.endswith(special):
            stripped = stripped[: -len(special)].rstrip()
    if not stripped:
        return text

    for pattern in (_DELIM_FORMULA_RE, _DELIM_DOLLAR_RE):
        match = pattern.fullmatch(stripped)
        if match:
            inner = match.group(1)
            # Refuse when the body still contains a delimiter: the reply held
            # several formulas and a greedy match would splice them together.
            if "\\[" in inner or "\\]" in inner or "$$" in inner:
                return text
            return inner.strip()

    match = _DELIM_FENCE_RE.fullmatch(stripped)
    if match:
        body = match.group("body")
        if "```" not in body:
            return body.rstrip()
    return text


'''

# --- code_formula_vlm_model.py --------------------------------------------

CFVM_HELPER_ANCHOR = "class CodeFormulaVlmModel("
CFVM_RETURN_ANCHOR = "            return text.lstrip()"
CFVM_PATCHED_RETURN = "            return _strip_outer_latex_wrapper(text.lstrip())"

# --- mineru_utils.py -------------------------------------------------------

MU_EQUATION_ANCHOR = """        elif region.type == "equation":
            document.add_text(
                label=DocItemLabel.FORMULA,
                text=text,"""
MU_EQUATION_PATCHED = """        elif region.type == "equation":
            document.add_text(
                label=DocItemLabel.FORMULA,
                text=_strip_outer_latex_wrapper(text),"""


PROMPT_MARKER = "# [docling-v100 patch:prompts]"

PROMPT_ANCHOR = '''        if label == "code":
            return "<code>"
        elif label == "formula":
            return "<formula>"'''

PROMPT_PATCHED = '''        # [docling-v100 patch:prompts] MinerU uses its own stage prompts; the
        # <code>/<formula> tokens are CodeFormulaV2/Granite-Docling control tags
        # and MinerU does not implement them (it answers with unrelated output,
        # e.g. OTSL table tokens for <code>). Opt-in via DOCLING_MINERU_PROMPTS.
        if os.environ.get("DOCLING_MINERU_PROMPTS", "").strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        ):
            if label == "code":
                return "\\nText Recognition:"
            elif label == "formula":
                return "\\nFormula Recognition:"
        if label == "code":
            return "<code>"
        elif label == "formula":
            return "<formula>"'''


ASR_MARKER = "# [docling-v100 patch:asr]"

ASR_ANCHOR = "            return DocumentConverter(format_options=format_options)"

ASR_PATCHED = '''            # [docling-v100 patch:asr] Route audio/video through an
            # OpenAI-compatible transcription endpoint. docling's default ASR is
            # inline whisper, which has no wheels for Python 3.14, and
            # docling-serve exposes no asr_* setting. Opt-in: set
            # DOCLING_ASR_API_URL (and optionally MODEL / LANGUAGE).
            import os as _asr_os

            _asr_url = _asr_os.environ.get("DOCLING_ASR_API_URL", "").strip()
            if _asr_url:
                from docling.datamodel.pipeline_options import (
                    ApiAsrOptions,
                    AsrPipelineOptions,
                    VideoPipelineOptions,
                )
                from docling.document_converter import (
                    AudioFormatOption,
                    VideoFormatOption,
                )

                _api_asr = ApiAsrOptions(
                    kind="api_model_options",
                    url=_asr_url,
                    model=_asr_os.environ.get("DOCLING_ASR_API_MODEL", "whisper-1"),
                    language=_asr_os.environ.get("DOCLING_ASR_API_LANGUAGE") or None,
                    timeout=float(
                        _asr_os.environ.get("DOCLING_ASR_API_TIMEOUT", "600")
                    ),
                )
                # Audio and video run different pipelines with different options
                # classes; VideoPipelineOptions adds frame sampling and diarization.
                format_options[InputFormat.AUDIO] = AudioFormatOption(
                    pipeline_options=AsrPipelineOptions(
                        asr_options=_api_asr,
                        enable_remote_services=True,
                    )
                )
                format_options[InputFormat.VIDEO] = VideoFormatOption(
                    pipeline_options=VideoPipelineOptions(
                        asr_options=_api_asr,
                        enable_remote_services=True,
                    )
                )

            return DocumentConverter(format_options=format_options)'''


def _ensure_re_import(text: str, path: Path) -> str:
    if "\nimport re\n" in text:
        return text
    if text.count("\nimport math\n") == 1:
        return text.replace("\nimport math\n", "\nimport math\nimport re\n", 1)
    if text.count("\nimport logging\n") == 1:
        return text.replace("\nimport logging\n", "\nimport logging\nimport re\n", 1)
    raise RuntimeError(f"Could not find a unique import anchor to add `import re` in {path}")


def patch_code_formula(path: Path) -> bool:
    text = path.read_text(encoding="utf-8")
    if MARKER in text:
        print(f"[patch-docling] {path} already patched; skipping.")
        return False

    if text.count(CFVM_HELPER_ANCHOR) != 1:
        raise RuntimeError(
            f"Expected exactly 1 {CFVM_HELPER_ANCHOR!r} in {path}, found {text.count(CFVM_HELPER_ANCHOR)}"
        )
    if text.count(CFVM_RETURN_ANCHOR) != 1:
        raise RuntimeError(
            f"Expected exactly 1 return anchor in {path}, found {text.count(CFVM_RETURN_ANCHOR)}"
        )

    text = _ensure_re_import(text, path)
    text = text.replace(CFVM_HELPER_ANCHOR, HELPER + CFVM_HELPER_ANCHOR, 1)
    text = text.replace(CFVM_RETURN_ANCHOR, CFVM_PATCHED_RETURN, 1)

    ast.parse(text)
    path.write_text(text, encoding="utf-8")
    print(f"[patch-docling] Patched {path}.")
    return True


def patch_code_formula_prompts(path: Path) -> bool:
    """Route MinerU's native stage prompts instead of CodeFormula control tags."""
    text = path.read_text(encoding="utf-8")
    if PROMPT_MARKER in text:
        print(f"[patch-docling] {path} already carries the prompt patch; skipping.")
        return False
    if text.count(PROMPT_ANCHOR) != 1:
        raise RuntimeError(
            f"Expected exactly 1 prompt anchor in {path}, found {text.count(PROMPT_ANCHOR)}"
        )
    text = _ensure_re_import(text, path)
    if "\nimport os\n" not in text:
        text = text.replace("\nimport re\n", "\nimport os\nimport re\n", 1)
    text = text.replace(PROMPT_ANCHOR, PROMPT_PATCHED, 1)
    ast.parse(text)
    path.write_text(text, encoding="utf-8")
    print(f"[patch-docling] Patched prompts in {path}.")
    return True


def patch_jobkit_asr(root: Path) -> bool:
    """Route audio/video conversion through an OpenAI-compatible ASR endpoint."""
    path = root / "docling_jobkit" / "convert" / "manager.py"
    if not path.exists():
        print(f"[patch-docling] {path} not found; skipping ASR patch.")
        return False
    text = path.read_text(encoding="utf-8")
    if ASR_MARKER in text:
        print(f"[patch-docling] {path} already carries the ASR patch; skipping.")
        return False
    if text.count(ASR_ANCHOR) != 1:
        raise RuntimeError(
            f"Expected exactly 1 converter anchor in {path}, found {text.count(ASR_ANCHOR)}"
        )
    text = text.replace(ASR_ANCHOR, ASR_PATCHED, 1)
    ast.parse(text)
    path.write_text(text, encoding="utf-8")
    print(f"[patch-docling] Patched ASR wiring in {path}.")
    return True


def patch_mineru_utils(path: Path) -> bool:
    text = path.read_text(encoding="utf-8")
    if MARKER in text:
        print(f"[patch-docling] {path} already patched; skipping.")
        return False

    if text.count(MU_EQUATION_ANCHOR) != 1:
        raise RuntimeError(
            f"Expected exactly 1 equation branch in {path}, found {text.count(MU_EQUATION_ANCHOR)}"
        )

    text = _ensure_re_import(text, path)
    # Helper lives in the code_formula module; import it lazily to avoid a cycle.
    helper_import = (
        "\n"
        + MARKER
        + "\nfrom docling.models.stages.code_formula.code_formula_vlm_model import ("
        + "\n    _strip_outer_latex_wrapper,"
        + "\n)\n"
    )
    anchor = "\n_log = logging.getLogger(__name__)\n"
    if text.count(anchor) != 1:
        raise RuntimeError(f"Expected exactly 1 logger anchor in {path}")
    text = text.replace(anchor, helper_import + anchor, 1)
    text = text.replace(MU_EQUATION_ANCHOR, MU_EQUATION_PATCHED, 1)

    ast.parse(text)
    path.write_text(text, encoding="utf-8")
    print(f"[patch-docling] Patched {path}.")
    return True


def main() -> None:
    if len(sys.argv) != 2:
        print(f"Usage: {sys.argv[0]} <site-packages-dir>", file=sys.stderr)
        sys.exit(2)
    root = Path(sys.argv[1])
    changed = False
    changed |= patch_code_formula(
        root / "docling" / "models" / "stages" / "code_formula" / "code_formula_vlm_model.py"
    )
    changed |= patch_code_formula_prompts(
        root / "docling" / "models" / "stages" / "code_formula" / "code_formula_vlm_model.py"
    )
    changed |= patch_jobkit_asr(root)
    changed |= patch_mineru_utils(root / "docling" / "utils" / "mineru_utils.py")
    print(f"[patch-docling] done (changed={changed}).")


if __name__ == "__main__":
    main()

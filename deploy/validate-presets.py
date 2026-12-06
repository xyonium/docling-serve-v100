#!/usr/bin/env python3
"""校验 deploy/docling.env 里的预设 JSON 能被当前 docling 版本正确解析。

为什么要这一步：docling 的预设 schema 会随版本变化（例如 1.30 用
`api_overrides`，1.41 改成 `engine_options`）。如果只升级镜像不同步参数，
服务能起来、请求却会 422/静默失败。把它放进 CI，升级时立刻暴露。

用法（在镜像内运行）：
    python validate-presets.py [--env-file /path/.env.example]
退出码 0 = 全部通过；非 0 = 有预设与当前版本不兼容。
"""
from __future__ import annotations

import argparse
import json
import sys

DEFAULTS = {
    "DOCLING_SERVE_CUSTOM_VLM_PRESETS": "VlmConvertOptions",
    "DOCLING_SERVE_CUSTOM_PICTURE_DESCRIPTION_PRESETS": "PictureDescriptionVlmEngineOptions",
    "DOCLING_SERVE_CUSTOM_CHART_EXTRACTION_PRESETS": "ChartExtractionVlmEngineOptions",
    "DOCLING_SERVE_CUSTOM_CODE_FORMULA_PRESETS": "CodeFormulaVlmOptions",
}


def parse_env_file(path: str) -> dict[str, str]:
    out: dict[str, str] = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            out[key.strip()] = value.strip()
    return out


def load_model(name: str):
    if name == "HybridChunkerOptions":
        from docling_jobkit.convert.chunking import HybridChunkerOptions

        return HybridChunkerOptions
    from docling.datamodel import pipeline_options as po

    model = getattr(po, name, None)
    if model is None:  # 旧/新版本可能换了模块
        try:
            from docling.datamodel.pipeline_options_vlm_model import (  # type: ignore
                PictureDescriptionVlmEngineOptions,
                VlmConvertOptions,
            )

            model = {
                "VlmConvertOptions": VlmConvertOptions,
                "PictureDescriptionVlmEngineOptions": PictureDescriptionVlmEngineOptions,
            }[name]
        except Exception:
            raise SystemExit(f"✗ 当前 docling 版本找不到 {name}，预设 schema 已变更")
    return model


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env-file", default="/d/docling.env")
    args = ap.parse_args()

    env = parse_env_file(args.env_file)
    failures = 0
    checked = 0

    for key, model_name in DEFAULTS.items():
        raw = env.get(key, "").strip()
        if not raw:
            print(f"· {key}: 未配置，跳过")
            continue
        try:
            presets = json.loads(raw)
        except json.JSONDecodeError as exc:
            print(f"✗ {key}: JSON 解析失败 -> {exc}")
            failures += 1
            continue

        model = load_model(model_name)
        for preset_id, body in presets.items():
            checked += 1
            try:
                model.model_validate(body)
                print(f"✓ {key}[{preset_id}] -> {model_name} 通过")
            except Exception as exc:
                failures += 1
                print(f"✗ {key}[{preset_id}] 与 {model_name} 不兼容:")
                for line in str(exc).splitlines()[:8]:
                    print(f"    {line}")

    # 默认预设必须存在，否则运行时会回退到内置模型
    default_key = env.get("DOCLING_SERVE_DEFAULT_VLM_PRESET", "").strip()
    if default_key:
        vlm = env.get("DOCLING_SERVE_CUSTOM_VLM_PRESETS", "").strip()
        try:
            names = set(json.loads(vlm).keys()) if vlm else set()
        except Exception:
            names = set()
        if default_key not in names and names:
            print(f"✗ DOCLING_SERVE_DEFAULT_VLM_PRESET={default_key} 不在自定义预设 {sorted(names)} 中")
            failures += 1

    # standard 子模型预设名必须是当前版本认识的，写错会静默回退默认值
    code_formula = env.get("DOCLING_SERVE_DEFAULT_CODE_FORMULA_PRESET", "").strip()
    if code_formula:
        try:
            import docling.datamodel.stage_model_specs as specs

            known = {
                getattr(specs, n).preset_id
                for n in dir(specs)
                if n.startswith("CODE_FORMULA_")
            }
            custom = env.get("DOCLING_SERVE_CUSTOM_CODE_FORMULA_PRESETS", "").strip()
            custom_names = set(json.loads(custom).keys()) if custom else set()
            known = known | custom_names
            if code_formula not in known:
                print(f"✗ DOCLING_SERVE_DEFAULT_CODE_FORMULA_PRESET={code_formula} 不在 {sorted(known)} 中")
                failures += 1
            else:
                print(f"✓ code_formula 预设 {code_formula} 存在")
        except Exception as exc:
            print(f"· 跳过 code_formula 预设检查: {exc}")

    print(f"\n检查 {checked} 个预设，失败 {failures} 个")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

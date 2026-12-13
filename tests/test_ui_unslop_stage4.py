"""4단계 정적 자산 규약: Bootstrap 죽은 vendor 와 daisyUI 전체 번들이 남지 않았는지 검증한다.

2026-12-13 B안 적용. 한 화면 CSS 의 94.5% 를 차지하던 daisyUI 번들과 적재되지 않던
Bootstrap vendor 를 지우고, 설정 모달·스위치·선택 상자를 Tailwind 유틸리티와
`.h-switch`·`.h-select` 컴포넌트로 대체한 상태를 고정한다.
"""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
STATIC_DIR = REPO_ROOT / "src" / "app" / "static"
TEMPLATES_DIR = REPO_ROOT / "src" / "app" / "templates"
BASE_HTML = TEMPLATES_DIR / "base.html"
TAILWIND_INPUT = STATIC_DIR / "css" / "tailwind.input.css"
TAILWIND_CSS = STATIC_DIR / "css" / "tailwind.css"
POSTCSS_CONFIG = REPO_ROOT / "postcss.config.mjs"

DAISYUI_CLASS_TOKENS = (
    "modal",
    "modal-box",
    "modal-backdrop",
    "toggle",
    "toggle-primary",
    "toggle-sm",
    "select",
    "select-bordered",
    "select-sm",
)

# 이름이 같은 로컬 클래스(배지 색상 변형 등)와 혼동하지 않도록 컴포넌트 기본 토큰만 본다.
# 색상·크기 변형 토큰은 기본 토큰과 함께 쓰일 때만 이 목록에 넣는다(loading-xs/sm 처럼).
DAISYUI_COMPONENT_CLASS_TOKENS = (
    "btn",
    "modal",
    "modal-box",
    "modal-backdrop",
    "toggle",
    "toggle-primary",
    "toggle-sm",
    "select",
    "select-bordered",
    "select-sm",
    "badge",
    "card",
    "alert",
    "dropdown",
    "dropdown-content",
    "tooltip",
    "tab",
    "tabs",
    "menu",
    "navbar",
    "drawer",
    "loading",
    "loading-spinner",
    "loading-xs",
    "loading-sm",
    "loading-md",
    "loading-lg",
    "loading-dots",
    "loading-ring",
    "loading-ball",
    "loading-bars",
    "loading-infinity",
    "join",
    "collapse",
    "stat",
    "divider",
    "kbd",
    "swap",
    "range",
    "radio",
    "checkbox",
    "form-control",
    "label-text",
    "input-bordered",
)

TEXT_SUFFIXES = (".html", ".css", ".js")


def _template_texts() -> dict[str, str]:
    return {
        str(path.relative_to(REPO_ROOT)): path.read_text(encoding="utf-8")
        for path in sorted(TEMPLATES_DIR.rglob("*.html"))
    }


def _static_texts() -> dict[str, str]:
    """우리가 쓰는 CSS/JS 만 본다. vendor 안의 서드파티 파일은 검사 대상이 아니다."""
    roots = (STATIC_DIR / "css", STATIC_DIR / "js")
    return {
        str(path.relative_to(REPO_ROOT)): path.read_text(encoding="utf-8")
        for root in roots
        for path in sorted(root.rglob("*"))
        if path.suffix in TEXT_SUFFIXES
    }


def test_bootstrap_and_daisyui_vendor_directories_are_gone():
    assert not (STATIC_DIR / "vendor" / "bootstrap").exists()
    assert not (STATIC_DIR / "vendor" / "daisyui").exists()


def test_no_bootstrap_reference_in_templates_styles_or_scripts():
    offenders = []
    for name, text in {**_template_texts(), **_static_texts()}.items():
        if re.search(r"bootstrap", text, re.IGNORECASE):
            offenders.append(name)
    assert offenders == [], f"Bootstrap 참조가 남았습니다: {offenders}"


def test_no_daisyui_reference_in_templates_styles_or_scripts():
    offenders = []
    for name, text in {**_template_texts(), **_static_texts()}.items():
        if "daisyui" in text.lower():
            offenders.append(name)
    assert offenders == [], f"daisyUI 참조가 남았습니다: {offenders}"


def test_no_daisyui_class_tokens_in_base_html():
    content = BASE_HTML.read_text(encoding="utf-8")
    class_values = " ".join(
        match[1] for match in re.findall(r"""class\s*=\s*(['"])(.*?)\1""", content, re.DOTALL)
    )
    found = sorted(
        token
        for token in DAISYUI_CLASS_TOKENS
        if re.search(rf"(?<![\w-]){re.escape(token)}(?![\w-])", class_values)
    )
    assert found == [], f"daisyUI 클래스 토큰이 남았습니다: {found}"


def test_settings_modal_uses_native_dialog_without_daisyui_classes():
    content = BASE_HTML.read_text(encoding="utf-8")
    match = re.search(r"<dialog[^>]*id=\"app_settings_modal\"[^>]*>", content)
    assert match is not None, "설정 모달 dialog 를 찾지 못했습니다"
    assert "modal" not in re.findall(r'class="([^"]*)"', match.group(0))[0].split()


def test_switch_and_select_components_are_defined_and_built():
    input_css = TAILWIND_INPUT.read_text(encoding="utf-8")
    assert ".h-switch" in input_css
    assert ".h-switch:checked" in input_css
    assert ".h-select" in input_css
    built = TAILWIND_CSS.read_text(encoding="utf-8")
    assert ".h-switch" in built, "빌드 산출물에 .h-switch 가 없습니다"
    assert ".h-select" in built, "빌드 산출물에 .h-select 가 없습니다"


def test_dark_color_scheme_is_declared():
    input_css = TAILWIND_INPUT.read_text(encoding="utf-8")
    assert re.search(r"\.dark\s*\{[^}]*color-scheme:\s*dark", input_css), (
        "다크 color-scheme 선언이 없습니다"
    )


def test_postcss_config_has_no_framework_leftovers():
    content = POSTCSS_CONFIG.read_text(encoding="utf-8")
    lowered = content.lower()
    assert "bootstrap" not in lowered
    assert "daisyui" not in lowered


def _border_color(css: str, selector_pattern: str) -> str:
    match = re.search(selector_pattern + r"\s*\{([^}]*)\}", css)
    assert match is not None, f"규칙을 찾지 못했습니다: {selector_pattern}"
    color = re.search(r"border-color:\s*([^;]+);", match.group(1))
    assert color is not None, f"border-color 가 없습니다: {selector_pattern}"
    return color.group(1).strip()


def test_badge_border_color_matches_each_theme():
    input_css = TAILWIND_INPUT.read_text(encoding="utf-8")
    light = _border_color(input_css, r"(?<![\w.-])\.badge")
    dark = _border_color(input_css, r"\.dark\s+\.badge")
    assert light == "oklch(96.1151% 0 0)", (
        "라이트 테마 배지 테두리색이 이전 daisyUI --b2 값과 다릅니다"
    )
    assert dark == "oklch(23.2607% 0.013807 253.100675)", (
        "다크 테마 배지 테두리색이 이전 daisyUI --b2 값과 다릅니다"
    )


def _class_attribute_tokens(text: str) -> set[str]:
    tokens: set[str] = set()
    for _quote, value in re.findall(r"""class\s*=\s*(['"`])(.*?)\1""", text, re.DOTALL):
        value = re.sub(r"\$\{[^}]*\}", " ", value)
        value = re.sub(r"\{\{.*?\}\}|\{%.*?%\}", " ", value, flags=re.DOTALL)
        tokens.update(token.strip("\"'`") for token in re.split(r"[\s\"']+", value))
    return {token for token in tokens if token}


def test_every_daisyui_class_token_in_templates_and_scripts_has_a_rule():
    present: set[str] = set()
    for path in sorted(STATIC_DIR.glob("js/**/*.js")):
        present.update(_class_attribute_tokens(path.read_text(encoding="utf-8")))
    for path in sorted(TEMPLATES_DIR.rglob("*.html")):
        present.update(_class_attribute_tokens(path.read_text(encoding="utf-8")))

    found = sorted(present.intersection(DAISYUI_COMPONENT_CLASS_TOKENS))
    input_css = TAILWIND_INPUT.read_text(encoding="utf-8")
    missing = [
        token
        for token in found
        if not re.search(rf"(?<![\w-])\.{re.escape(token)}(?![\w-])", input_css)
    ]
    assert missing == [], (
        "대체 규칙 없이 남은 daisyUI 클래스 토큰입니다: "
        + ", ".join(missing)
        + f" (전체 검출: {', '.join(found)})"
    )


def _rule_body(css: str, selector: str) -> str:
    match = re.search(rf"(?<![\w-])\.{re.escape(selector)}(?![\w-])\s*\{{([^}}]*)\}}", css)
    assert match is not None, f"규칙을 찾지 못했습니다: .{selector}"
    return match.group(1)


def test_loading_spinner_rules_match_previous_bundle_values():
    input_css = TAILWIND_INPUT.read_text(encoding="utf-8")
    body = _rule_body(input_css, "loading")
    assert "pointer-events: none" in body
    assert "display: inline-block" in body
    assert "aspect-ratio: 1/1" in body
    assert "width: 1.5rem" in body
    assert "background-color: currentColor" in body
    assert "mask-size: 100%" in body
    assert "mask-repeat: no-repeat" in body
    assert "mask-position: center" in body
    assert "mask-image:" in body
    assert "stroke-dasharray" in body
    assert "animation:" not in body
    assert "animation-name" not in body

    spinner = _rule_body(input_css, "loading-spinner")
    assert "mask-image:" in spinner
    assert "stroke-dasharray" in spinner
    assert "width: 1rem" in _rule_body(input_css, "loading-xs")
    assert "width: 1.25rem" in _rule_body(input_css, "loading-sm")


def test_no_tw_transform_variable_hacks_left():
    input_css = TAILWIND_INPUT.read_text(encoding="utf-8")
    assert "--tw-rotate" not in input_css
    assert "--tw-scale-x" not in input_css

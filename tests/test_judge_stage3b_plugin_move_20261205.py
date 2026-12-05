"""판정 엔진 3b 특수 함수 플러그인 이동이 순수 이동인지 확인합니다.

기준 해시는 다음 명령으로 ``main`` 코드의 이동 전 함수에서 계산했습니다.

.. code-block:: console

   PYTHONPATH=. python3 - <<'PY'
   import hashlib
   import inspect

   from src.app.services import method_reclass_rules as rules

   names = [
       "_document_negation", "_declared_cost", "_cost_band_price_only", "_r7_fallback",
       "_is_colonless_decision_heading", "_is_heading_line", "_heading_spans",
       "_heading_only", "_body_compact", "_r8b1_safe_low_price", "_quote_title_like",
       "_strip_parentheses", "_grade_quote", "_scan_method_quote", "_negative_quote",
       "_r13_conditional_low_price", "_r14_decision_context",
       "_r14_contract_article_decision", "_r14_limited_low_price",
   ]
   for name in names:
       source = inspect.getsource(getattr(rules, name))
       print(name, hashlib.sha256(source.encode()).hexdigest())
   PY
"""

from __future__ import annotations

import hashlib
import inspect

BASELINE_FUNCTION_SHA256 = {
    "_document_negation": "de800a34539d0878c12fc36abecef2b9ae0825e5a67bc86e5adab5351a2bf1b4",
    "_declared_cost": "2d2c259cf36045cf90979e8bbb28336326fcdf2a77c6176ba790176eb42909b9",
    "_cost_band_price_only": "7983b4d69d6dca66cacfacc593f8ff726fd17f25760c12e405ae069ec3695743",
    "_r7_fallback": "9fdf599d74462bdf06d8bb63669974a5abf5678482377a021013ca4e44663a2c",
    "_is_colonless_decision_heading": "a19c723237e2f0bd020207c258a64c15c0d18ffd0ec681cd12e76b297810cc00",
    "_is_heading_line": "189a6b4d24dc60d93a9b597e1d7280edef4630b2991475212080b00b245fbc05",
    "_heading_spans": "61c8ab107a5ae6ec410d2f2e22ae22120762077bd284b08b23455e97c9689fa5",
    "_heading_only": "ae2dd82d74f70604b8f8e5bbc7f816b6ae8199382e76ccf2a776d4948981c76a",
    "_body_compact": "885620cbd6257bdd57ed7837128d737bd0607039fdba9861395e9a88f15f4d0e",
    "_r8b1_safe_low_price": "b0afa60292195eae55694b6875fd806180b706302e1eb98dcb332788d6c06ceb",
    "_quote_title_like": "114dc681774f484636b43dfccfbaa369787fa00dedc33e514fdad53b1b469f0a",
    "_strip_parentheses": "482f70988febd44b7e06f37b114add8879b9741d24366dd32d4477fe8173a065",
    "_grade_quote": "4c23e9a44fb0fff240c9820ee708109ac5f446f39dcaf96b7fd5f17f0c8cc26f",
    "_scan_method_quote": "00c3ed27823036c26ad5c0a966fd91239c0615f9e3828d9d9a28c3bc8a78da6a",
    "_negative_quote": "610fcfd97f3940e5de7c1593be38b09a0f8c9c6bfb1a3e5c06f726aae0c89d75",
    "_r13_conditional_low_price": "5760154f4f5aee516b2ef77200920d2358179dc2248efc03b826fb38bb978ca2",
    "_r14_decision_context": "32ac7549cd0a1772b18ae419f6d7b3c15bbfb91d75cb9680b5c407a936a77713",
    "_r14_contract_article_decision": "99d8978663d801432415938e44635f395318197d03b368ea36aa49412ed148ba",
    "_r14_limited_low_price": "ea03d4ab65d3c05327d00fb5894eba42b67662522b3c0a15dfa6e1092de6bfe6",
}


def test_special_functions_are_re_exported_from_plugin_without_source_changes() -> None:
    from src.app.services import method_reclass_rules
    from src.app.services.judge.plugins import method_reclass

    for name, expected_sha256 in BASELINE_FUNCTION_SHA256.items():
        plugin_function = getattr(method_reclass, name)
        legacy_function = getattr(method_reclass_rules, name)

        assert plugin_function.__module__ == "src.app.services.judge.plugins.method_reclass"
        assert legacy_function is plugin_function
        assert hashlib.sha256(inspect.getsource(plugin_function).encode()).hexdigest() == (
            expected_sha256
        )

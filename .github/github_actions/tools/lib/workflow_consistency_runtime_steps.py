"""Canonical release-critical agent-runtime validation command inventory."""

AGENT_RUNTIME_VALIDATION_STEPS = [
    (
        'Run OpenAI release payload and determinism self-tests',
        'python project_sources/agent_runtime/tests/openai_gpt_release_payload_selftest.py',
        'OpenAI release payload and determinism self-tests failed.',
    ),
    (
        'Run OpenAI release WebUI limits self-tests',
        'python project_sources/agent_runtime/tests/openai_gpt_release_webui_limits_selftest.py',
        'OpenAI release WebUI limits self-tests failed.',
    ),
    (
        'Run OpenAI release filesystem safety self-tests',
        'python project_sources/agent_runtime/tests/openai_gpt_release_paths_selftest.py',
        'OpenAI release filesystem safety self-tests failed.',
    ),
    (
        'Run OpenAI release manifest contract self-tests',
        'python project_sources/agent_runtime/tests/openai_gpt_release_manifest_selftest.py',
        'OpenAI release manifest contract self-tests failed.',
    ),
    (
        'Run OpenAI release version and handoff self-tests',
        'python project_sources/agent_runtime/tests/openai_gpt_release_version_selftest.py',
        'OpenAI release version and handoff self-tests failed.',
    ),
    (
        'Validate shared agent source contract',
        'python project_sources/agent_runtime/tools/validate_shared_agent_source_contract.py',
        'Shared agent source contract validation failed.',
    ),
    (
        'Run shared agent source contract self-tests',
        'python project_sources/agent_runtime/tests/validate_shared_agent_source_contract_selftest.py',
        'Shared agent source contract self-tests failed.',
    ),
    (
        'Verify agent behavior adapter materialization',
        'python project_sources/agent_runtime/tools/materialize_agent_behavior_adapters.py --check',
        'Agent behavior adapter materialization check failed.',
    ),
    (
        'Run agent behavior adapter self-tests',
        'python project_sources/agent_runtime/tests/materialize_agent_behavior_adapters_selftest.py',
        'Agent behavior adapter self-tests failed.',
    ),
    (
        'Verify agent knowledge projection',
        'python project_sources/agent_runtime/tools/project_agent_knowledge.py --check',
        'Agent knowledge projection check failed.',
    ),
    (
        'Run agent knowledge projection self-tests',
        'python project_sources/agent_runtime/tests/project_agent_knowledge_selftest.py',
        'Agent knowledge projection self-tests failed.',
    ),
    (
        'Run Gemini Knowledge consolidation evaluation self-tests',
        'python project_sources/agent_runtime/tests/evaluate_gemini_knowledge_consolidation_selftest.py',
        'Gemini Knowledge consolidation evaluation self-tests failed.',
    ),
    (
        'Verify OpenAI DCOIR package materialization',
        'python project_sources/agent_runtime/tools/build_openai_dcoir_analyst.py --check',
        'OpenAI DCOIR package materialization check failed.',
    ),
    (
        'Run OpenAI DCOIR package self-tests',
        'python project_sources/agent_runtime/tests/build_openai_dcoir_analyst_selftest.py',
        'OpenAI DCOIR package self-tests failed.',
    ),
    (
        'Verify OpenAI USB package materialization',
        'python project_sources/agent_runtime/tools/build_openai_usb_reporting.py --check',
        'OpenAI USB package materialization check failed.',
    ),
    (
        'Run OpenAI USB package self-tests',
        'python project_sources/agent_runtime/tests/build_openai_usb_reporting_selftest.py',
        'OpenAI USB package self-tests failed.',
    ),
    (
        'Run OpenAI builder behavior snapshot self-tests',
        'python project_sources/agent_runtime/tests/openai_builder_behavior_snapshot_selftest.py',
        'OpenAI builder behavior snapshot self-tests failed.',
    ),
    (
        'Run OpenAI builder instruction contract self-tests',
        'python project_sources/agent_runtime/tests/openai_builder_instruction_contract_selftest.py',
        'OpenAI builder instruction contract self-tests failed.',
    ),
    (
        'Run OpenAI builder source contract self-tests',
        'python project_sources/agent_runtime/tests/openai_builder_source_contract_selftest.py',
        'OpenAI builder source contract self-tests failed.',
    ),
    (
        'Run OpenAI builder package assembly self-tests',
        'python project_sources/agent_runtime/tests/openai_builder_package_assembly_selftest.py',
        'OpenAI builder package assembly self-tests failed.',
    ),
    (
        'Run OpenAI builder Knowledge projection self-tests',
        'python project_sources/agent_runtime/tests/openai_builder_knowledge_projection_selftest.py',
        'OpenAI builder Knowledge projection self-tests failed.',
    ),
    (
        'Run OpenAI builder validation kernel self-tests',
        'python project_sources/agent_runtime/tests/openai_builder_validation_kernel_selftest.py',
        'OpenAI builder validation kernel self-tests failed.',
    ),
    (
        'Run OpenAI builder manifest validation self-tests',
        'python project_sources/agent_runtime/tests/openai_builder_manifest_validation_selftest.py',
        'OpenAI builder manifest validation self-tests failed.',
    ),
    (
        'Run USB reporting behavior scorer self-tests',
        'python project_sources/agent_runtime/tests/score_usb_reporting_behavior_selftest.py',
        'USB reporting behavior scorer self-tests failed.',
    ),
    (
        'Run agent release parity self-tests',
        'python project_sources/agent_runtime/tests/report_agent_release_parity_selftest.py',
        'Agent release parity self-tests failed.',
    ),
]

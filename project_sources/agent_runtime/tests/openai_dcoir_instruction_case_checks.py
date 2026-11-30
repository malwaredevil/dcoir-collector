"""Target-specific instruction-contract mutation checks."""


class OpenAIDCOIRInstructionCaseChecks:
    def test_missing_behavioral_marker_fails(self) -> None:
        path = self.instructions_path
        path.write_text(
            path.read_text(encoding='utf-8').replace('bounded absence', 'empty result'),
            encoding='utf-8',
        )
        self.assert_error_contains('zero_result missing Instructions marker', check=False)

    def test_missing_task_boundary_marker_fails(self) -> None:
        path = self.instructions_path
        path.write_text(
            path.read_text(encoding='utf-8').replace(
                'Classify the current task, not keywords', 'Classify by keyword'
            ),
            encoding='utf-8',
        )
        self.assert_error_contains(
            'general_nontriage_keyword_boundary missing Instructions marker',
            check=False,
        )

    def test_missing_action_state_marker_fails(self) -> None:
        path = self.instructions_path
        path.write_text(
            path.read_text(encoding='utf-8').replace('planned action:', 'planned:'),
            encoding='utf-8',
        )
        self.assert_error_contains('required static contract marker', check=False)

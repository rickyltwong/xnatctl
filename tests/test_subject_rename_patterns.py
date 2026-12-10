from __future__ import annotations

import json
import tempfile
from pathlib import Path

from xnatctl.cli.subject import _load_patterns_file, _projects_in_patterns_file
from xnatctl.services.subjects import plan_pattern_renames


def test_patterns_file_load_and_apply_template() -> None:
    patterns = {
        "patterns": [
            {
                "project": "TESTPROJ",
                "match": r"^(ABC\d{3})$",
                "to": "{project}_00{1}",
                "description": "ABCNNN -> TESTPROJ_00ABCNNN",
            }
        ]
    }

    with tempfile.TemporaryDirectory() as tmp:
        patterns_path = Path(tmp) / "patterns.json"
        patterns_path.write_text(json.dumps(patterns), encoding="utf-8")

        rules = _load_patterns_file(path=str(patterns_path), project="TESTPROJ")

        planned = plan_pattern_renames(["ABC123", "ABC1234"], rules, "TESTPROJ")

        assert planned == [("ABC123", "TESTPROJ_00ABC123", "ABCNNN -> TESTPROJ_00ABCNNN")]


def test_the_first_rule_that_matches_the_whole_label_wins() -> None:
    patterns = {
        "patterns": [
            {"project": "TESTPROJ", "match": r"SUB(\d+)", "to": "S{1}"},
            {"project": "TESTPROJ", "match": r"SUB(\d+)_v\d", "to": "V{1}"},
            {"project": "TESTPROJ", "match": r"SUB(\d)", "to": "never"},
        ]
    }

    with tempfile.TemporaryDirectory() as tmp:
        patterns_path = Path(tmp) / "patterns.json"
        patterns_path.write_text(json.dumps(patterns), encoding="utf-8")

        rules = _load_patterns_file(path=str(patterns_path), project="TESTPROJ")

        planned = plan_pattern_renames(["SUB1", "SUB2_v1", "OTHER"], rules, "TESTPROJ")

        assert planned == [("SUB1", "S1", None), ("SUB2_v1", "V2", None)]


def test_projects_in_patterns_file_extracts_unique_projects() -> None:
    patterns = {
        "patterns": [
            {"project": "TESTPROJ", "match": r"^A$", "to": "{project}_{1}"},
            {"project": "TESTPROJ", "match": r"^B$", "to": "{project}_{1}"},
            {"project": "OTHERPROJ", "match": r"^C$", "to": "{project}_{1}"},
        ]
    }

    with tempfile.TemporaryDirectory() as tmp:
        patterns_path = Path(tmp) / "patterns.json"
        patterns_path.write_text(json.dumps(patterns), encoding="utf-8")

        projects = _projects_in_patterns_file(str(patterns_path))
        assert projects == {"TESTPROJ", "OTHERPROJ"}


def test_a_rule_without_a_target_is_dropped() -> None:
    patterns = {
        "patterns": [
            {"project": "TESTPROJ", "match": r"SUB(\d+)", "to": ""},
            {"project": "TESTPROJ", "match": r"SUB(\d+)", "to": "S{1}"},
        ]
    }

    with tempfile.TemporaryDirectory() as tmp:
        patterns_path = Path(tmp) / "patterns.json"
        patterns_path.write_text(json.dumps(patterns), encoding="utf-8")

        rules = _load_patterns_file(path=str(patterns_path), project="TESTPROJ")

        assert plan_pattern_renames(["SUB1"], rules, "TESTPROJ") == [("SUB1", "S1", None)]

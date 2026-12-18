from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Any
from unittest.mock import MagicMock

import pytest
from conftest import make_response

from xnatctl.core.exceptions import (
    ClientRequestError,
    InputValidationError,
    NetworkError,
    OperationError,
    PermissionDeniedError,
    ResourceExistsError,
    ResourceNotFoundError,
    ServerError,
)
from xnatctl.models.project import Project
from xnatctl.services.projects import ProjectService

XNAT_NS = "http://nrg.wustl.edu/xnat"


@pytest.fixture
def mock_client() -> MagicMock:
    client = MagicMock()
    client.base_url = "https://xnat.example.org"
    return client


@pytest.fixture
def service(mock_client: MagicMock) -> ProjectService:
    return ProjectService(mock_client)


SAMPLE_PROJECT_ROW = {
    "ID": "PROJ01",
    "label": "PROJ01",
    "name": "Test Project",
    "secondary_ID": "SEC01",
    "pi_firstname": "Jane",
    "pi_lastname": "Doe",
    "accessibility": "private",
    "URI": "/data/projects/PROJ01",
}


class TestProjectList:
    def test_list_top_level_array(self, service: ProjectService, mock_client: MagicMock) -> None:
        mock_client.get.return_value = make_response([SAMPLE_PROJECT_ROW])

        result = service.list()

        assert len(result) == 1
        assert result[0].id == "PROJ01"

    def test_list_returns_projects(self, service: ProjectService, mock_client: MagicMock) -> None:
        mock_client.get.return_value = make_response(
            {"ResultSet": {"Result": [SAMPLE_PROJECT_ROW]}}
        )

        result = service.list()

        assert len(result) == 1
        assert isinstance(result[0], Project)
        assert result[0].id == "PROJ01"
        assert result[0].name == "Test Project"
        mock_client.get.assert_called_once()

    def test_list_with_limit(self, service: ProjectService, mock_client: MagicMock) -> None:
        rows = [
            {**SAMPLE_PROJECT_ROW, "ID": f"PROJ{i:02d}", "label": f"PROJ{i:02d}"} for i in range(5)
        ]
        mock_client.get.return_value = make_response({"ResultSet": {"Result": rows}})

        result = service.list(limit=2)

        assert len(result) == 2

    def test_list_accessible_param(self, service: ProjectService, mock_client: MagicMock) -> None:
        mock_client.get.return_value = make_response({"ResultSet": {"Result": []}})

        service.list(accessible=True)

        call_kwargs = mock_client.get.call_args
        assert call_kwargs[1]["params"]["accessible"] == "true"

    def test_list_empty(self, service: ProjectService, mock_client: MagicMock) -> None:
        mock_client.get.return_value = make_response({"ResultSet": {"Result": []}})

        result = service.list()

        assert result == []


class TestProjectGet:
    def test_get_items_response(self, service: ProjectService, mock_client: MagicMock) -> None:
        mock_client.get.return_value = make_response(
            {
                "items": [
                    {
                        "data_fields": {
                            "ID": "PROJ01",
                            "name": "Test Project",
                            "secondary_ID": "SEC01",
                        }
                    }
                ]
            }
        )

        result = service.get("PROJ01")

        assert isinstance(result, Project)
        assert result.id == "PROJ01"
        assert result.secondary_id == "SEC01"

    def test_get_returns_project(self, service: ProjectService, mock_client: MagicMock) -> None:
        mock_client.get.return_value = make_response(
            {"ResultSet": {"Result": [SAMPLE_PROJECT_ROW]}}
        )

        result = service.get("PROJ01")

        assert isinstance(result, Project)
        assert result.id == "PROJ01"
        assert result.pi_firstname == "Jane"

    def test_get_not_found_empty_results(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get.return_value = make_response({"ResultSet": {"Result": []}})

        with pytest.raises(ResourceNotFoundError):
            service.get("MISSING")

    def test_get_not_found_404(self, service: ProjectService, mock_client: MagicMock) -> None:
        mock_client.get.side_effect = ResourceNotFoundError("resource", "/data/projects/GONE")

        with pytest.raises(ResourceNotFoundError):
            service.get("GONE")


class TestProjectCreate:
    def _missing_then(
        self, mock_client: MagicMock, row: dict[str, Any], current: str = "protected"
    ) -> None:
        mock_client.get.side_effect = [
            ResourceNotFoundError("resource", "/data/projects/NEWPROJ"),
            make_response(text=current, content_type="text/plain"),
            make_response({"ResultSet": {"Result": [row]}}),
        ]
        mock_client.put.return_value = make_response("", content_type="text/plain")

    @staticmethod
    def _document(mock_client: MagicMock) -> ET.Element:
        body = mock_client.put.call_args_list[0].kwargs["content"]
        assert isinstance(body, bytes)
        return ET.fromstring(body.decode("utf-8"))

    def test_puts_the_xml_then_sets_accessibility_then_reads_back(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        self._missing_then(mock_client, SAMPLE_PROJECT_ROW)

        result = service.create(
            "NEWPROJ",
            name="New Project",
            description="A test",
            keywords="mri pet",
            pi_firstname="Ada",
            pi_lastname="Smith",
            accessibility="public",
        )

        assert isinstance(result, Project)
        mock_client.post.assert_not_called()
        create_call, access_call = mock_client.put.call_args_list
        assert create_call.args == ("/data/projects/NEWPROJ",)
        assert create_call.kwargs["headers"] == {"Content-Type": "application/xml; charset=UTF-8"}
        assert create_call.kwargs["max_retries"] == 0
        root = self._document(mock_client)
        assert root.tag == f"{{{XNAT_NS}}}projectData"
        assert root.attrib == {"ID": "NEWPROJ", "secondary_ID": "NEWPROJ"}
        assert [(child.tag.split("}")[1], child.text) for child in root] == [
            ("name", "New Project"),
            ("description", "A test"),
            ("keywords", "mri pet"),
            ("PI", None),
        ]
        pi = root.find(f"{{{XNAT_NS}}}PI")
        assert pi is not None
        assert [(c.tag.split("}")[1], c.text) for c in pi] == [
            ("firstname", "Ada"),
            ("lastname", "Smith"),
        ]
        assert access_call.args == ("/data/projects/NEWPROJ/accessibility/public",)

    def test_an_accessibility_already_in_place_is_not_set_again(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        self._missing_then(mock_client, SAMPLE_PROJECT_ROW, current="private")

        service.create("NEWPROJ", accessibility="private")

        assert mock_client.put.call_count == 1

    def test_non_ascii_text_is_sent_as_utf8(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        self._missing_then(mock_client, SAMPLE_PROJECT_ROW)

        service.create("NEWPROJ", name="Étude", pi_firstname="Zoë", pi_lastname="Müller")

        root = self._document(mock_client)
        assert root.findtext(f"{{{XNAT_NS}}}name") == "Étude"
        assert root.findtext(f"{{{XNAT_NS}}}PI/{{{XNAT_NS}}}firstname") == "Zoë"
        assert root.findtext(f"{{{XNAT_NS}}}PI/{{{XNAT_NS}}}lastname") == "Müller"

    @pytest.mark.parametrize(
        "error",
        [
            PermissionDeniedError(resource="/data/projects/NEWPROJ"),
            ClientRequestError(409, "PUT", "/data/projects/NEWPROJ", "conflict"),
        ],
        ids=["403", "409"],
    )
    def test_a_refused_create_is_reported_as_it_is(
        self, service: ProjectService, mock_client: MagicMock, error: Exception
    ) -> None:
        mock_client.get.side_effect = ResourceNotFoundError("resource", "/data/projects/NEWPROJ")
        mock_client.put.side_effect = error

        with pytest.raises(type(error)):
            service.create("NEWPROJ")

        assert mock_client.put.call_count == 1

    def test_name_defaults_to_the_id_and_optional_fields_are_left_out(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        self._missing_then(mock_client, SAMPLE_PROJECT_ROW)

        service.create("NEWPROJ")

        root = self._document(mock_client)
        assert [(child.tag.split("}")[1], child.text) for child in root] == [("name", "NEWPROJ")]
        assert mock_client.put.call_args_list[1].args == (
            "/data/projects/NEWPROJ/accessibility/private",
        )

    def test_blank_pi_names_leave_the_pi_out(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        self._missing_then(mock_client, SAMPLE_PROJECT_ROW)

        service.create("NEWPROJ", pi_firstname="  ", pi_lastname="")

        root = self._document(mock_client)
        assert root.find(f"{{{XNAT_NS}}}PI") is None

    def test_pi_names_are_sent_as_given(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        self._missing_then(mock_client, SAMPLE_PROJECT_ROW)

        service.create("NEWPROJ", pi_firstname=" Jane", pi_lastname="Smith ")

        root = self._document(mock_client)
        assert root.findtext(f"{{{XNAT_NS}}}PI/{{{XNAT_NS}}}firstname") == " Jane"
        assert root.findtext(f"{{{XNAT_NS}}}PI/{{{XNAT_NS}}}lastname") == "Smith "

    def test_markup_is_kept_as_text(self, service: ProjectService, mock_client: MagicMock) -> None:
        self._missing_then(mock_client, SAMPLE_PROJECT_ROW)

        service.create(
            "NEWPROJ",
            name='A & B <"x">',
            description="</xnat:description>",
            keywords="a<b",
            pi_firstname="O'Brien & co",
            pi_lastname="<Smith>",
        )

        root = self._document(mock_client)
        assert root.findtext(f"{{{XNAT_NS}}}name") == 'A & B <"x">'
        assert root.findtext(f"{{{XNAT_NS}}}description") == "</xnat:description>"
        assert root.findtext(f"{{{XNAT_NS}}}keywords") == "a<b"
        assert root.findtext(f"{{{XNAT_NS}}}PI/{{{XNAT_NS}}}firstname") == "O'Brien & co"
        assert root.findtext(f"{{{XNAT_NS}}}PI/{{{XNAT_NS}}}lastname") == "<Smith>"

    def test_refuses_a_project_that_already_exists(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get.return_value = make_response(
            {"ResultSet": {"Result": [SAMPLE_PROJECT_ROW]}}
        )

        with pytest.raises(ResourceExistsError, match="project already exists: PROJ01"):
            service.create("PROJ01", name="Other")

        mock_client.put.assert_not_called()

    def test_an_empty_answer_is_not_taken_as_missing(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get.return_value = make_response({"ResultSet": {"Result": []}})

        with pytest.raises(ResourceExistsError):
            service.create("NEWPROJ")

        mock_client.put.assert_not_called()

    def test_a_denied_check_sends_nothing(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get.side_effect = PermissionDeniedError(resource="/data/projects/NEWPROJ")

        with pytest.raises(PermissionDeniedError):
            service.create("NEWPROJ")

        mock_client.put.assert_not_called()

    def test_an_unknown_accessibility_sends_nothing(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        with pytest.raises(InputValidationError, match="accessibility must be one of"):
            service.create("NEWPROJ", accessibility="privtae")

        mock_client.get.assert_not_called()
        mock_client.put.assert_not_called()

    @pytest.mark.parametrize(
        "field", ["name", "description", "keywords", "pi_firstname", "pi_lastname"]
    )
    @pytest.mark.parametrize("value", ["a\x0bb", "\x0b"], ids=["inside", "alone"])
    def test_a_control_character_sends_nothing(
        self, service: ProjectService, mock_client: MagicMock, field: str, value: str
    ) -> None:
        # Refused even when the field would otherwise count as blank.
        with pytest.raises(InputValidationError, match=f"{field} holds a character"):
            service.create("NEWPROJ", **{field: value})

        mock_client.get.assert_not_called()
        mock_client.put.assert_not_called()

    @pytest.mark.parametrize("partner", [None, "", "   "], ids=["none", "empty", "blank"])
    @pytest.mark.parametrize(
        ("given", "missing"),
        [("pi_firstname", "pi_lastname"), ("pi_lastname", "pi_firstname")],
    )
    def test_one_pi_name_sends_nothing(
        self,
        service: ProjectService,
        mock_client: MagicMock,
        given: str,
        missing: str,
        partner: str | None,
    ) -> None:
        # XNAT 1.9.2.1 answers HTTP 500 to a PI without a first name.
        with pytest.raises(InputValidationError, match="both the PI's first and last name") as exc:
            service.create("NEWPROJ", **{given: "Smith", missing: partner})

        assert exc.value.field == missing
        mock_client.get.assert_not_called()
        mock_client.put.assert_not_called()

    @pytest.mark.parametrize(
        "error",
        [
            PermissionDeniedError(resource="/data/projects/NEWPROJ/accessibility/private"),
            ServerError(500, "PUT", "/data/projects/NEWPROJ/accessibility/private", "boom"),
            NetworkError("https://xnat.example.org", "Timeout after 60s"),
        ],
        ids=["403", "500", "network"],
    )
    def test_a_failed_accessibility_says_the_project_exists_and_how_to_fix_it(
        self, service: ProjectService, mock_client: MagicMock, error: Exception
    ) -> None:
        self._missing_then(mock_client, SAMPLE_PROJECT_ROW)
        mock_client.put.side_effect = [make_response("", content_type="text/plain"), error]

        with pytest.raises(OperationError) as excinfo:
            service.create("NEWPROJ")

        message = str(excinfo.value)
        assert "project NEWPROJ was created" in message
        assert "accessibility is unconfirmed" in message
        assert "xnatctl project access NEWPROJ --set private --yes, with the same profile" in (
            message
        )

    def test_a_create_without_a_clear_answer_says_so_and_sets_nothing_else(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get.side_effect = ResourceNotFoundError("resource", "/data/projects/NEWPROJ")
        mock_client.put.side_effect = NetworkError("https://xnat.example.org", "Timeout after 60s")

        with pytest.raises(OperationError) as excinfo:
            service.create("NEWPROJ", accessibility="protected")

        message = str(excinfo.value)
        assert "whether it exists is unknown" in message
        assert "xnatctl project show NEWPROJ" in message
        assert "xnatctl project access NEWPROJ --set protected --yes, with the same profile" in (
            message
        )
        assert mock_client.put.call_count == 1

    def test_a_malformed_read_back_says_both_writes_succeeded(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        self._missing_then(mock_client, {"name": "no ID field"})

        with pytest.raises(OperationError, match="created with accessibility private"):
            service.create("NEWPROJ")

    def test_line_endings_arrive_as_newlines(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        self._missing_then(mock_client, SAMPLE_PROJECT_ROW)

        service.create("NEWPROJ", description="line one\r\nline two\rthree")

        root = self._document(mock_client)
        assert root.findtext(f"{{{XNAT_NS}}}description") == "line one\nline two\nthree"

    def test_text_goes_as_one_cdata_section(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        # XNAT drops each blank piece of text its parser reports, and the parser
        # reports text in pieces split at every escaped character: escaped, the
        # space between "&" and "<" came back missing from XNAT 1.9.2.1.
        self._missing_then(mock_client, SAMPLE_PROJECT_ROW)

        service.create("NEWPROJ", name="Étude & <markup>")

        body = mock_client.put.call_args_list[0].kwargs["content"].decode("utf-8")
        assert "<xnat:name><![CDATA[Étude & <markup>]]></xnat:name>" in body

    def test_a_cdata_terminator_in_the_text_survives(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        self._missing_then(mock_client, SAMPLE_PROJECT_ROW)

        service.create("NEWPROJ", name="a ]]> b ]]>")

        root = self._document(mock_client)
        assert root.findtext(f"{{{XNAT_NS}}}name") == "a ]]> b ]]>"

    def test_a_control_character_in_the_id_names_the_id(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        with pytest.raises(InputValidationError, match="project_id holds a character"):
            service.create("A\x0bB")

        mock_client.put.assert_not_called()

    def test_a_failed_read_back_says_both_writes_succeeded(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get.side_effect = [
            ResourceNotFoundError("resource", "/data/projects/NEWPROJ"),
            make_response(text="protected", content_type="text/plain"),
            ServerError(500, "GET", "/data/projects/NEWPROJ", "boom"),
        ]
        mock_client.put.return_value = make_response("", content_type="text/plain")

        with pytest.raises(OperationError, match="created with accessibility private"):
            service.create("NEWPROJ")

        assert mock_client.put.call_count == 2

    def test_a_failed_accessibility_check_says_the_project_exists(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get.side_effect = [
            ResourceNotFoundError("resource", "/data/projects/NEWPROJ"),
            ServerError(500, "GET", "/data/projects/NEWPROJ/accessibility", "boom"),
        ]
        mock_client.put.return_value = make_response("", content_type="text/plain")

        with pytest.raises(OperationError, match="project NEWPROJ was created"):
            service.create("NEWPROJ")


class TestProjectDelete:
    def test_delete_returns_true(self, service: ProjectService, mock_client: MagicMock) -> None:
        mock_client.delete.return_value = make_response("")

        assert service.delete("PROJ01") is True
        mock_client.delete.assert_called_once()

    def test_delete_with_remove_files(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        mock_client.delete.return_value = make_response("")

        service.delete("PROJ01", remove_files=True)

        call_kwargs = mock_client.delete.call_args
        assert call_kwargs[1]["params"]["removeFiles"] == "true"


class TestProjectGetSubjects:
    def test_get_subjects(self, service: ProjectService, mock_client: MagicMock) -> None:
        rows = [{"ID": "SUBJ01", "label": "Subject 1"}]
        mock_client.get.return_value = make_response({"ResultSet": {"Result": rows}})

        result = service.get_subjects("PROJ01")

        assert len(result) == 1
        assert result[0]["ID"] == "SUBJ01"

    def test_get_subjects_with_limit(self, service: ProjectService, mock_client: MagicMock) -> None:
        rows = [{"ID": f"SUBJ{i:02d}"} for i in range(5)]
        mock_client.get.return_value = make_response({"ResultSet": {"Result": rows}})

        result = service.get_subjects("PROJ01", limit=2)

        assert len(result) == 2


class TestProjectGetSessions:
    def test_get_sessions(self, service: ProjectService, mock_client: MagicMock) -> None:
        rows = [{"ID": "EXP01", "label": "Session 1"}]
        mock_client.get.return_value = make_response({"ResultSet": {"Result": rows}})

        result = service.get_sessions("PROJ01")

        assert len(result) == 1
        assert result[0]["ID"] == "EXP01"


class TestProjectRawAccessors:
    def test_list_rows_returns_raw_rows(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get_json.return_value = {"ResultSet": {"Result": [SAMPLE_PROJECT_ROW]}}

        rows = service.list_rows("ID,name,pi_lastname,description")

        assert rows == [SAMPLE_PROJECT_ROW]
        mock_client.get_json.assert_called_once_with(
            "/data/projects", params={"columns": "ID,name,pi_lastname,description"}
        )

    def test_list_rows_tolerates_top_level_array(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get_json.return_value = [SAMPLE_PROJECT_ROW]

        assert service.list_rows("ID") == [SAMPLE_PROJECT_ROW]

    def test_get_detail_items_response(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get_json.return_value = {
            "items": [{"data_fields": {"ID": "PROJ01", "secondary_ID": "SEC01"}}]
        }

        detail = service.get_detail("PROJ01")

        assert detail == {"ID": "PROJ01", "secondary_ID": "SEC01"}
        mock_client.get_json.assert_called_once_with("/data/projects/PROJ01")

    def test_get_detail_resultset_response(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get_json.return_value = {"ResultSet": {"Result": [SAMPLE_PROJECT_ROW]}}

        assert service.get_detail("PROJ01") == SAMPLE_PROJECT_ROW

    def test_get_detail_missing_returns_none(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get_json.return_value = {"ResultSet": {"Result": []}}

        assert service.get_detail("GONE") is None

    def test_subject_rows(self, service: ProjectService, mock_client: MagicMock) -> None:
        mock_client.get_json.return_value = {"ResultSet": {"Result": [{"ID": "SUBJ01"}]}}

        rows = service.subject_rows("PROJ01")

        assert rows == [{"ID": "SUBJ01"}]
        mock_client.get_json.assert_called_once_with("/data/projects/PROJ01/subjects")

    def test_experiment_rows(self, service: ProjectService, mock_client: MagicMock) -> None:
        mock_client.get_json.return_value = {"ResultSet": {"Result": [{"ID": "EXP01"}]}}

        rows = service.experiment_rows("PROJ01")

        assert rows == [{"ID": "EXP01"}]
        mock_client.get_json.assert_called_once_with("/data/projects/PROJ01/experiments")


class TestProjectSetAccessibility:
    def test_set_accessibility(self, service: ProjectService, mock_client: MagicMock) -> None:
        mock_client.put.return_value = make_response("", content_type="text/plain")

        result = service.set_accessibility("PROJ01", "public")

        assert result is True
        call_args = mock_client.put.call_args
        assert "/data/projects/PROJ01/accessibility/public" in call_args[0][0]


class TestProjectGetAccessibility:
    def test_get_accessibility_reads_plain_text(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get.return_value = make_response(text="private", content_type="text/plain")

        result = service.get_accessibility("PROJ01")

        assert result == "private"
        mock_client.get.assert_called_once_with("/data/projects/PROJ01/accessibility")


class TestProjectListUsers:
    def test_list_users_returns_rows(self, service: ProjectService, mock_client: MagicMock) -> None:
        mock_client.get_json.return_value = [{"login": "jsmith", "email": "j@example.org"}]

        result = service.list_users("PROJ01")

        assert result == [{"login": "jsmith", "email": "j@example.org"}]
        mock_client.get_json.assert_called_once_with("/data/projects/PROJ01/users")


class TestProjectGrant:
    def test_grant_puts_singular_group_id(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        mock_client.put.return_value = make_response("", content_type="text/plain")

        service.grant("PROJ01", "jsmith", "owner")

        mock_client.put.assert_called_once_with("/data/projects/PROJ01/users/PROJ01_owner/jsmith")

    def test_grant_rejects_invalid_role(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        from xnatctl.core.exceptions import InputValidationError

        with pytest.raises(InputValidationError, match="owner, member, collaborator"):
            service.grant("PROJ01", "jsmith", "superadmin")

        mock_client.put.assert_not_called()


class TestProjectRevoke:
    def test_revoke_deletes_group_id_verbatim(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get_json.return_value = [
            {"login": "jsmith", "GROUP_ID": "PROJ01_collaborator"},
        ]
        mock_client.delete.return_value = make_response("", content_type="text/plain")

        removed = service.revoke("PROJ01", "jsmith")

        assert removed == ["PROJ01_collaborator"]
        mock_client.delete.assert_called_once_with(
            "/data/projects/PROJ01/users/PROJ01_collaborator/jsmith"
        )

    def test_revoke_does_not_substring_match_a_lookalike_group(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get_json.return_value = [
            {"login": "jsmith", "GROUP_ID": "PROJ01_all_members_and_owners"},
        ]
        mock_client.delete.return_value = make_response("", content_type="text/plain")

        removed = service.revoke("PROJ01", "jsmith")

        assert removed == ["PROJ01_all_members_and_owners"]
        mock_client.delete.assert_called_once_with(
            "/data/projects/PROJ01/users/PROJ01_all_members_and_owners/jsmith"
        )

    def test_revoke_removes_from_every_group_a_multi_group_user_holds(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get_json.return_value = [
            {"login": "jsmith", "GROUP_ID": "PROJ01_member"},
            {"login": "jsmith", "GROUP_ID": "PROJ01_owner"},
        ]
        mock_client.delete.return_value = make_response("", content_type="text/plain")

        removed = service.revoke("PROJ01", "jsmith")

        assert removed == ["PROJ01_member", "PROJ01_owner"]
        assert mock_client.delete.call_count == 2
        mock_client.delete.assert_any_call("/data/projects/PROJ01/users/PROJ01_member/jsmith")
        mock_client.delete.assert_any_call("/data/projects/PROJ01/users/PROJ01_owner/jsmith")

    def test_revoke_unknown_user_raises_not_found(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get_json.return_value = [{"login": "someoneelse"}]

        with pytest.raises(ResourceNotFoundError):
            service.revoke("PROJ01", "jsmith")

        mock_client.delete.assert_not_called()

    def test_revoke_unresolvable_group_raises_input_validation_error(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        from xnatctl.core.exceptions import InputValidationError

        mock_client.get_json.return_value = [{"login": "jsmith"}]

        with pytest.raises(InputValidationError):
            service.revoke("PROJ01", "jsmith")

        mock_client.delete.assert_not_called()

    def test_revoke_mixed_resolvable_and_unresolvable_deletes_nothing(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        from xnatctl.core.exceptions import InputValidationError

        mock_client.get_json.return_value = [
            {"login": "jsmith", "GROUP_ID": "PROJ01_member"},
            {"login": "jsmith"},
        ]

        with pytest.raises(InputValidationError):
            service.revoke("PROJ01", "jsmith")

        mock_client.delete.assert_not_called()

    def test_revoke_deduplicates_repeated_group_id_rows(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get_json.return_value = [
            {"login": "jsmith", "GROUP_ID": "PROJ01_member"},
            {"login": "jsmith", "GROUP_ID": "PROJ01_member"},
        ]
        mock_client.delete.return_value = make_response("", content_type="text/plain")

        removed = service.revoke("PROJ01", "jsmith")

        assert removed == ["PROJ01_member"]
        mock_client.delete.assert_called_once_with(
            "/data/projects/PROJ01/users/PROJ01_member/jsmith"
        )


class TestProjectAccessRequests:
    def test_access_requests_hits_project_scoped_route(
        self, service: ProjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get_json.return_value = [{"par_id": "42", "login": "jsmith"}]

        result = service.access_requests("PROJ01")

        assert result == [{"par_id": "42", "login": "jsmith"}]
        mock_client.get_json.assert_called_once_with("/data/projects/PROJ01/pars")

    def test_access_requests_has_no_resolve_method(self) -> None:
        assert not hasattr(ProjectService, "resolve_access_request")

"""``ProjectService.create`` against a real XNAT.

Pins what the unit tests can only assume: XNAT accepts the project document
as a PUT, keeps its text fields (markup included), and applies the requested
accessibility, which XNAT does not take from the document.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest

from xnatctl.core.exceptions import ResourceExistsError, XNATCtlError
from xnatctl.services.projects import ProjectService

pytestmark = [pytest.mark.integration, pytest.mark.timeout(300)]


@pytest.fixture
def project_id(xnat_client: Any) -> Iterator[str]:
    project_id = f"xctl{uuid.uuid4().hex[:12]}"
    yield project_id
    try:
        xnat_client.delete(f"/data/projects/{project_id}", params={"removeFiles": "true"})
    except XNATCtlError as exc:
        print(f"\nWARNING: could not delete test project {project_id}: {exc}")


@pytest.mark.parametrize("accessibility", ["protected", "public", "private"])
def test_create_keeps_the_details_and_the_accessibility(
    xnat_client: Any, project_id: str, accessibility: str
) -> None:
    service = ProjectService(xnat_client)

    # XNAT refuses a title another project already uses, so each title
    # carries the ID.
    name = f"Étude & <markup> {project_id}"
    created = service.create(
        project_id,
        name=name,
        description="Created by the integration tier",
        pi_firstname="Zoë",
        pi_lastname="Müller",
        accessibility=accessibility,
    )

    assert created.id == project_id
    assert created.name == name
    assert created.description == "Created by the integration tier"
    assert service.get_accessibility(project_id) == accessibility
    rows = xnat_client.get_json("/data/projects", params={"format": "json"})["ResultSet"]["Result"]
    (row,) = [r for r in rows if r.get("ID") == project_id]
    assert (row.get("pi_firstname"), row.get("pi_lastname")) == ("Zoë", "Müller")


def test_create_refuses_an_existing_project(xnat_client: Any, project_id: str) -> None:
    service = ProjectService(xnat_client)
    service.create(project_id, name=f"First {project_id}")

    with pytest.raises(ResourceExistsError):
        service.create(project_id, name=f"Second {project_id}")

    assert service.get(project_id).name == f"First {project_id}"

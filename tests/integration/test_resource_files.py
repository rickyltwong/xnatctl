"""Selective resource download (``resource download --include``) against a real XNAT.

Pins what the unit tests can only assume: the shape of a real file listing's
``URI`` and ``digest`` for nested files, and the per-file endpoint answering a
path with a segment that needs quoting.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.timeout(600)]

LABEL = "SELTEST"
FILES = {
    "README": b"top-level file\n",
    ".bidsignore": b"extra/\n",
    "sub-01/ses-01/anat/sub-01_ses-01_T1w.json": b'{"EchoTime": 0.003}\n',
    "sub-01/ses-01/anat/my file.json": b'{"note": "a name with a space"}\n',
    "sub-01/ses-01/func/sub-01_ses-01_bold.json": b'{"RepetitionTime": 2}\n',
}


@pytest.fixture(scope="module")
def resource(xnat_client: Any, integration_project: str, tmp_path_factory: Any) -> Any:
    from xnatctl.models.hierarchy import ProjectRef, ResourceRef
    from xnatctl.services.resources import ResourceService

    source = tmp_path_factory.mktemp("selective_src")
    for rel, body in FILES.items():
        path = source.joinpath(*rel.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)

    parent = ProjectRef(project_id=integration_project)
    ResourceService(xnat_client).upload_directory(
        resource_label=LABEL, directory_path=source, parent=parent
    )
    return ResourceRef(parent=parent, resource_label=LABEL)


def test_the_listing_has_a_nested_uri_and_an_md5_for_every_file(
    xnat_client: Any, integration_project: str, resource: Any
) -> None:
    data = xnat_client.get_json(f"/data/projects/{integration_project}/resources/{LABEL}/files")
    rows = data["ResultSet"]["Result"]

    uris = sorted(row["URI"] for row in rows)
    assert len(uris) == len(FILES), uris
    assert all(re.search(r"/resources/[^/]+/files/", uri) for uri in uris), uris
    assert any(uri.endswith("/files/sub-01/ses-01/anat/my file.json") for uri in uris), uris
    digests = {row["URI"].rsplit("/files/", 1)[1]: row.get("digest") for row in rows}
    assert digests == {rel: hashlib.md5(body).hexdigest() for rel, body in FILES.items()}


def test_selected_files_download_under_their_paths(
    xnat_client: Any, resource: Any, tmp_path: Path
) -> None:
    from xnatctl.services.downloads import DownloadService

    service = DownloadService(xnat_client)
    out = tmp_path / "out"

    files = service.find_resource_files(
        resource, globs=["*/anat/*", ".bidsignore"], patterns=[], output_dir=out
    )
    outcome = service.download_resource_files(resource, files, out)

    assert [(f.path, f.error) for f in files] == [
        (".bidsignore", None),
        ("sub-01/ses-01/anat/my file.json", None),
        ("sub-01/ses-01/anat/sub-01_ses-01_T1w.json", None),
    ]
    assert all(f.digest is not None for f in files)
    assert outcome.stopped_by is None
    assert [r.error for r in outcome.results] == [None, None, None]
    for f in files:
        assert out.joinpath(*f.path.split("/")).read_bytes() == FILES[f.path]
    assert not (out / "README").exists()
    assert not (out / "sub-01" / "ses-01" / "func").exists()

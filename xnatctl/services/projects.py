"""Project service for XNAT project operations."""

from __future__ import annotations

import builtins
import re
from typing import Any
from xml.sax.saxutils import quoteattr

import httpx

from xnatctl.core.exceptions import (
    InputValidationError,
    OperationError,
    ResourceExistsError,
    ResourceNotFoundError,
    XNATConnectionError,
    XNATCtlError,
)
from xnatctl.core.validation import quote_path_segment
from xnatctl.models.hierarchy import ProjectRef
from xnatctl.models.project import Project

from .base import BaseService
from .hierarchy import HierarchyService

_VALID_PROJECT_ROLES = ("owner", "member", "collaborator")


def _validate_project_role(role: str) -> str:
    if role not in _VALID_PROJECT_ROLES:
        raise InputValidationError(
            f"Invalid role '{role}'. Valid roles: {', '.join(_VALID_PROJECT_ROLES)}",
            field="role",
            value=role,
        )
    return role


def _row_login(row: dict[str, Any]) -> str:
    return str(row.get("login") or row.get("username") or row.get("ID") or "").strip()


def _row_group_id(row: dict[str, Any]) -> str:
    return str(row.get("GROUP_ID") or row.get("groupname") or row.get("group") or "").strip()


class ProjectService(BaseService):
    """Service for XNAT project operations."""

    def list(
        self,
        accessible: bool = True,
        limit: int | None = None,
    ) -> builtins.list[Project]:
        """List projects.

        Args:
            accessible: Only list accessible projects
            limit: Maximum number of results

        Returns:
            List of Project objects
        """
        path = "/data/projects"
        params: dict[str, Any] = {"format": "json"}

        if accessible:
            params["accessible"] = "true"
        if limit is not None:
            params["limit"] = str(limit)

        data = self._get(path, params=params)
        results = HierarchyService.extract_rows(data)

        if limit is not None:
            results = results[:limit]

        return [Project(**r) for r in results]

    def get(self, project_id: str) -> Project:
        """Get project details.

        Args:
            project_id: Project ID

        Returns:
            Project object

        Raises:
            ResourceNotFoundError: If project not found
        """
        path = f"/data/projects/{quote_path_segment(project_id)}"
        params = {"format": "json"}

        try:
            data = self._get(path, params=params)
        except ResourceNotFoundError as e:
            raise ResourceNotFoundError("project", project_id) from e

        item = HierarchyService.extract_first_item(data) if isinstance(data, dict) else None
        if item is not None:
            fields, _meta = item
            return Project.model_validate(fields)

        results = HierarchyService.extract_rows(data)
        if results:
            return Project.model_validate(results[0])
        raise ResourceNotFoundError("project", project_id)

    def create(
        self,
        project_id: str,
        name: str | None = None,
        description: str | None = None,
        keywords: str | None = None,
        pi_firstname: str | None = None,
        pi_lastname: str | None = None,
        accessibility: str = "private",
    ) -> Project:
        """Create a new project.

        Checks that the project does not exist yet, PUTs the project's XML
        document without retrying it after a server error or timeout, then
        reads its accessibility and sets it with a PUT to the project's
        ``accessibility`` endpoint if it differs: XNAT creates a project from
        the document as protected. Two creates of the same ID at the same
        moment can both pass the check.

        Args:
            project_id: Project ID (must be unique)
            name: Project name (defaults to project_id)
            description: Project description
            keywords: Space-separated keywords
            pi_firstname: PI first name; give both PI names or neither
            pi_lastname: PI last name
            accessibility: Access level (private, protected, public)

        Returns:
            Created Project object

        Raises:
            InputValidationError: If ``accessibility`` is not one of the three
                levels, only one PI name is given, or a value holds a
                character XML cannot carry. Nothing is sent.
            ResourceExistsError: If the server has the project already. A PUT
                to an existing project would overwrite its details.
            OperationError: If the create got no clear answer, so whether the
                project exists is unknown, or the project was created but
                checking or setting its accessibility, or reading it back,
                failed.
        """
        if accessibility not in PROJECT_ACCESSIBILITY:
            raise InputValidationError(
                f"accessibility must be one of {', '.join(PROJECT_ACCESSIBILITY)}",
                field="accessibility",
                value=accessibility,
            )
        document = _project_xml(
            project_id,
            name=name or project_id,
            description=description,
            keywords=keywords,
            pi_firstname=pi_firstname,
            pi_lastname=pi_lastname,
        )
        path = f"/data/projects/{quote_path_segment(project_id)}"
        try:
            self.client.get(path, params={"format": "json"})
        except ResourceNotFoundError:
            pass
        else:
            raise ResourceExistsError("project", project_id)

        fix = (
            f"xnatctl project access {project_id} --set {accessibility} --yes, "
            "with the same profile"
        )
        try:
            self._put(
                path,
                content=document.encode("utf-8"),
                headers={"Content-Type": "application/xml; charset=UTF-8"},
                max_retries=0,
            )
        except XNATConnectionError as e:
            raise OperationError(
                "create",
                f"the create of project {project_id} got no clear answer, so whether it "
                f"exists is unknown: {e}. Check with xnatctl project show {project_id}; "
                f"if it exists, set its accessibility with: {fix}",
            ) from e
        try:
            if self.get_accessibility(project_id) != accessibility:
                self.set_accessibility(project_id, accessibility)
        except XNATCtlError as e:
            raise OperationError(
                "create",
                f"project {project_id} was created, but making its accessibility "
                f"{accessibility} failed, so its accessibility is unconfirmed: {e}. "
                f"Set it with: {fix}",
            ) from e
        try:
            return self.get(project_id)
        except (XNATCtlError, ValueError) as e:
            raise OperationError(
                "create",
                f"project {project_id} was created with accessibility {accessibility}, "
                f"but reading it back failed: {e}",
            ) from e

    def delete(
        self,
        project_id: str,
        remove_files: bool = False,
    ) -> bool:
        """Delete a project.

        Args:
            project_id: Project ID
            remove_files: Also remove files from filesystem

        Returns:
            True if successful
        """
        path = f"/data/projects/{quote_path_segment(project_id)}"
        params: dict[str, Any] = {}

        if remove_files:
            params["removeFiles"] = "true"

        return self._delete(path, params=params)

    def get_subjects(
        self,
        project_id: str,
        limit: int | None = None,
    ) -> builtins.list[dict[str, Any]]:
        """Get subjects in a project.

        Args:
            project_id: Project ID
            limit: Maximum number of results

        Returns:
            List of subject data dicts
        """
        path = f"/data/projects/{quote_path_segment(project_id)}/subjects"
        params = {"format": "json"}

        data = self._get(path, params=params)
        results = HierarchyService.extract_rows(data)

        if limit is not None:
            results = results[:limit]

        return results

    def get_sessions(
        self,
        project_id: str,
        limit: int | None = None,
    ) -> builtins.list[dict[str, Any]]:
        """Get sessions/experiments in a project.

        Args:
            project_id: Project ID
            limit: Maximum number of results

        Returns:
            List of session data dicts
        """
        path = f"/data/projects/{quote_path_segment(project_id)}/experiments"
        params = {"format": "json"}

        data = self._get(path, params=params)
        results = HierarchyService.extract_rows(data)

        if limit is not None:
            results = results[:limit]

        return results

    def set_accessibility(
        self,
        project_id: str,
        accessibility: str,
    ) -> bool:
        """Set project accessibility level.

        Args:
            project_id: Project ID
            accessibility: Access level (private, protected, public)

        Returns:
            True if successful
        """
        path = (
            f"/data/projects/{quote_path_segment(project_id)}"
            f"/accessibility/{quote_path_segment(accessibility)}"
        )
        self._put(path)
        return True

    def get_accessibility(self, project_id: str) -> str:
        """Get a project's accessibility level.

        Args:
            project_id: Project ID.

        Returns:
            One of ``"private"``, ``"protected"``, ``"public"``.
        """
        path = f"/data/projects/{quote_path_segment(project_id)}/accessibility"
        resp = self.client.get(path)
        return resp.text.strip()

    def list_users(self, project_id: str) -> builtins.list[dict[str, Any]]:
        """List a project's users and their group membership.

        Args:
            project_id: Project ID.

        Returns:
            List of raw user rows, as XNAT returns them.
        """
        data = self.client.get_json(f"/data/projects/{quote_path_segment(project_id)}/users")
        if isinstance(data, list):
            return data
        return HierarchyService.extract_rows(data) if isinstance(data, dict) else []

    def grant(self, project_id: str, username: str, role: str) -> httpx.Response:
        """Grant a user a role on a project.

        Args:
            project_id: Project ID.
            username: XNAT username.
            role: One of ``owner``, ``member``, ``collaborator``.

        Raises:
            InputValidationError: If ``role`` is not one of the valid roles.
        """
        role = _validate_project_role(role)
        group_id = f"{project_id}_{role}"
        path = (
            f"/data/projects/{quote_path_segment(project_id)}"
            f"/users/{quote_path_segment(group_id)}/{quote_path_segment(username)}"
        )
        return self.client.put(path)

    def revoke(self, project_id: str, username: str) -> builtins.list[str]:
        """Revoke a user's project membership, from every group they are in.

        A user appears once per group they belong to in the
        ``/data/projects/{ID}/users`` listing (one row per membership, not
        one row per user), so a user who somehow holds more than one role on
        the same project is removed from ALL of them. Every membership row is
        resolved and validated BEFORE any DELETE is issued -- a user with one
        resolvable and one unresolvable membership must fail outright rather
        than silently revoking the resolvable one and reporting full success
        while the other membership survives untouched.

        Args:
            project_id: Project ID.
            username: XNAT username.

        Returns:
            The distinct XNAT group IDs the user was removed from (a
            duplicate membership row, e.g. from a server-side join quirk,
            issues one DELETE, not one per row).

        Raises:
            ResourceNotFoundError: If ``username`` is not a member of the project.
            InputValidationError: If any of the user's membership rows lacks
                a resolvable group ID.
        """
        rows = self.list_users(project_id)
        user_rows = [row for row in rows if _row_login(row).casefold() == username.casefold()]

        if not user_rows:
            raise ResourceNotFoundError("project user", f"{project_id}/{username}")

        group_ids: builtins.list[str] = []
        seen: set[str] = set()
        for row in user_rows:
            group_id = _row_group_id(row)
            if not group_id:
                raise InputValidationError(
                    f"Found {username} in project {project_id} but at least one of "
                    "their membership rows carried no resolvable group ID -- refusing "
                    "to revoke a subset of their access.",
                    field="username",
                    value=username,
                )
            if group_id not in seen:
                seen.add(group_id)
                group_ids.append(group_id)

        removed: builtins.list[str] = []
        for group_id in group_ids:
            path = (
                f"/data/projects/{quote_path_segment(project_id)}"
                f"/users/{quote_path_segment(group_id)}/{quote_path_segment(username)}"
            )
            self.client.delete(path)
            removed.append(group_id)
        return removed

    def access_requests(self, project_id: str) -> builtins.list[dict[str, Any]]:
        """List a project's access requests (XNAT's PARS), pending and resolved.

        Args:
            project_id: Project ID.

        Returns:
            List of raw access-request rows (``par_id``, ``proj_id``,
            ``level``, ``create_date``, ``email``, ``login``,
            ``secondary_id``, ``approved``, ``approval_date``).

        The underlying query (xnat-web's ``ProjectPARListResource``) carries
        no ``approval_date IS NULL`` filter -- unlike the global, self-service
        ``/data/pars`` listing -- so this returns every request ever made for
        the project, not just pending ones. ``approved``/``approval_date``
        show each row's resolution state.

        There is deliberately no method here to approve or deny a request:
        XNAT's PAR resolution (``PUT /data/pars/{id}``, confirmed against
        ``ProjectAccessRequest.process()``) always acts on the CURRENT
        SESSION USER, ignoring who the request was actually for -- an
        invitation is accepted by the invitee logging in and responding to
        it themselves, not resolved by an admin on someone else's behalf.
        Calling it from an admin session would add the ADMIN to the project's
        group, not the intended user. Stock XNAT does not expose admin-side
        PAR resolution over REST at all.
        """
        data = self.client.get_json(f"/data/projects/{quote_path_segment(project_id)}/pars")
        if isinstance(data, list):
            return data
        return HierarchyService.extract_rows(data) if isinstance(data, dict) else []

    def list_rows(self, columns: str) -> builtins.list[dict[str, Any]]:
        """Return raw project rows for the requested columns."""
        data = self.client.get_json("/data/projects", params={"columns": columns})
        return HierarchyService.extract_rows(data)

    def get_detail(self, project_id: str) -> dict[str, Any] | None:
        """Return a project's raw detail row, or ``None`` if not found."""
        data = self.client.get_json(
            HierarchyService.build_project_path(ProjectRef(project_id=project_id))
        )
        item = HierarchyService.extract_first_item(data)
        if item is not None:
            return item[0]
        rows = HierarchyService.extract_rows(data)
        return rows[0] if rows else None

    def subject_rows(self, project_id: str) -> builtins.list[dict[str, Any]]:
        """Return raw subject rows for a project."""
        data = self.client.get_json(
            HierarchyService.build_project_path(ProjectRef(project_id=project_id), "subjects")
        )
        return HierarchyService.extract_rows(data)

    def experiment_rows(self, project_id: str) -> builtins.list[dict[str, Any]]:
        """Return raw experiment rows for a project."""
        data = self.client.get_json(
            HierarchyService.build_project_path(ProjectRef(project_id=project_id), "experiments")
        )
        return HierarchyService.extract_rows(data)


PROJECT_ACCESSIBILITY = ("private", "protected", "public")

# Characters XML 1.0 cannot carry, even escaped.
_NOT_XML_CHAR = re.compile(r"[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def _xml_text(field: str, value: str) -> str:
    if _NOT_XML_CHAR.search(value):
        raise InputValidationError(
            f"{field} holds a character that XML cannot carry",
            field=field,
            value=value,
        )
    # XNAT's XML reader drops every blank piece of text the parser hands it,
    # and the parser splits text at each escaped character, so the space in
    # "A &amp; &lt;B" would be lost. A CDATA section has no escaped characters
    # to split at. Line endings arrive as newlines, as XML requires.
    return "<![CDATA[" + value.replace("]]>", "]]]]><![CDATA[>") + "]]>"


def _project_xml(
    project_id: str,
    *,
    name: str,
    description: str | None,
    keywords: str | None,
    pi_firstname: str | None,
    pi_lastname: str | None,
) -> str:
    """Build the ``xnat:projectData`` document that creates a project."""
    _xml_text("project_id", project_id)
    for field, value in (("pi_firstname", pi_firstname), ("pi_lastname", pi_lastname)):
        if value:
            _xml_text(field, value)
    firstname = pi_firstname if pi_firstname and pi_firstname.strip() else None
    lastname = pi_lastname if pi_lastname and pi_lastname.strip() else None
    if (firstname is None) != (lastname is None):
        raise InputValidationError(
            "give both the PI's first and last name, or neither",
            field="pi_lastname" if firstname else "pi_firstname",
        )
    elements = [f"<xnat:name>{_xml_text('name', name)}</xnat:name>"]
    if description:
        elements.append(
            f"<xnat:description>{_xml_text('description', description)}</xnat:description>"
        )
    if keywords:
        elements.append(f"<xnat:keywords>{_xml_text('keywords', keywords)}</xnat:keywords>")
    if firstname and lastname:
        elements.append(
            f"<xnat:PI><xnat:firstname>{_xml_text('pi_firstname', firstname)}</xnat:firstname>"
            f"<xnat:lastname>{_xml_text('pi_lastname', lastname)}</xnat:lastname></xnat:PI>"
        )
    return (
        f"<xnat:projectData ID={quoteattr(project_id)} secondary_ID={quoteattr(project_id)}"
        f' xmlns:xnat="http://nrg.wustl.edu/xnat">{"".join(elements)}</xnat:projectData>'
    )

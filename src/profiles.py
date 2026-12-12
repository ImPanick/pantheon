# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a person says about themselves, and who may read each part (`B2552`).

Team collaboration plan, phase 1 (the owner, 2026-12-11: *"This will also
entail expanding the User Profiles - to include names etc… More identifiable
areas for users."*). A profile had a display name, an email, a phone and an
about; people working together need to find and recognise each other, so it
grows to the fields below. Only the display name is always shown; every other
field carries its own visibility, which its person chooses within the widest
an admin allows, so nothing is shown further than both agree.

* **Visibility**, widest to narrowest: everyone on this Pantheon, people who
  share a group with them (`src/groups`, `B2553`), admins, only the person.
* **Required**: an admin may require first and last name, work email and job
  title. A required field can't be cleared; one left empty is listed so the
  Account tab can ask for it.
* **Locked**: a field the organization's sign-in (OIDC or SAML) supplied is
  filled from it at each sign-in and changed there, not here.
* **No protected attributes**: no birth date, gender, race, religion or
  health field, so a profile is never special-category data (GDPR Art. 9).

The directory (`GET /api/people`, `routes/people_routes.py`) returns each
person with only what the asker may see. An admin chooses whether it lists the
whole install, only the people each asker shares a group with, or nobody.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

#: Visibility, widest first.
LEVELS = ("everyone", "groups", "admins", "me")
LEVEL_WORDS = {"everyone": "Everyone", "groups": "People in my groups",
               "admins": "Admins only", "me": "Only me"}

#: `(field, label, default visibility)`, in the order a card shows them. The
#: display name is shown to everyone always and has no visibility of its own.
FIELDS = (
    ("display_name", "Display name", "everyone"),
    ("first_name", "First name", "everyone"),
    ("last_name", "Last name", "everyone"),
    ("preferred_name", "Preferred name", "everyone"),
    ("email", "Work email", "groups"),
    ("title", "Job title", "everyone"),
    ("department", "Department or unit", "everyone"),
    ("time_zone", "Time zone", "groups"),
    ("working_hours", "Working hours", "groups"),
    ("pronouns", "Pronouns", "groups"),
    ("phone", "Phone", "admins"),
    ("bio", "About", "everyone"),
    ("skills", "Skills or areas of work", "everyone"),
    ("avatar", "Picture", "everyone"),
)
LABELS = {f: label for f, label, _ in FIELDS}
DEFAULT_VISIBILITY = {f: level for f, _, level in FIELDS}
#: The fields whose visibility a person sets (everything but the display name).
VISIBLE_BY_CHOICE = tuple(f for f, _, _ in FIELDS if f != "display_name")
#: The fields an admin may require.
REQUIRABLE = ("first_name", "last_name", "email", "title")
#: What an organization's sign-in may fill, and lock.
FROM_SIGN_IN = ("first_name", "last_name", "email")

DIRECTORY = ("install", "groups", "off")
DEFAULT_POLICY: Dict[str, Any] = {"required": [], "widest": {}, "directory": "install"}


def _rank(level: str) -> int:
    return LEVELS.index(level) if level in LEVELS else len(LEVELS) - 1


def narrower(a: str, b: str) -> str:
    """The narrower of two visibilities."""
    return a if _rank(a) >= _rank(b) else b


def clean_policy(raw: Any) -> Dict[str, Any]:
    """An admin's profile policy, checked. Raises ValueError with a sentence."""
    raw = raw if isinstance(raw, dict) else {}
    required = raw.get("required", [])
    if not isinstance(required, list) or any(f not in REQUIRABLE for f in required):
        raise ValueError("Only first name, last name, work email and job title can be required.")
    widest = raw.get("widest", {})
    if not isinstance(widest, dict):
        raise ValueError("The widest visibility is a field and a level for each.")
    for field, level in widest.items():
        if field not in VISIBLE_BY_CHOICE:
            raise ValueError(f"There is no profile field called {str(field)[:40]}.")
        if level not in LEVELS:
            raise ValueError("A visibility is everyone, groups, admins or me.")
    directory = raw.get("directory", "install")
    if directory not in DIRECTORY:
        raise ValueError("The directory is install (everyone signed in), groups "
                         "(people who share a group) or off.")
    return {"required": [f for f in REQUIRABLE if f in required],
            "widest": {f: widest[f] for f in VISIBLE_BY_CHOICE if f in widest and widest[f] != "everyone"},
            "directory": directory}


def policy_of(config: Dict[str, Any]) -> Dict[str, Any]:
    """The policy stored in the accounts file, or the defaults."""
    try:
        return clean_policy(config.get("profile_policy") or DEFAULT_POLICY)
    except ValueError:
        return dict(DEFAULT_POLICY)


def clean_visibility(raw: Any) -> Dict[str, str]:
    """A person's visibility choices, checked. Raises ValueError."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("Visibility is a field and a level for each.")
    out = {}
    for field, level in raw.items():
        if field not in VISIBLE_BY_CHOICE:
            raise ValueError(f"There is no profile field called {str(field)[:40]}.")
        if level not in LEVELS:
            raise ValueError("A visibility is everyone, groups, admins or me.")
        out[field] = level
    return out


def effective_visibility(stored: Dict[str, Any], policy: Dict[str, Any]) -> Dict[str, str]:
    """Each field's visibility in force: the person's choice (or the default),
    held to the widest the admin allows."""
    chosen = stored.get("visibility") if isinstance(stored.get("visibility"), dict) else {}
    widest = policy.get("widest") or {}
    out = {"display_name": "everyone"}
    for field in VISIBLE_BY_CHOICE:
        level = chosen.get(field) if chosen.get(field) in LEVELS else DEFAULT_VISIBILITY[field]
        out[field] = narrower(level, widest.get(field, "everyone"))
    return out


def shares_group(viewer: str, person: str) -> bool:
    """Whether two people are in an unarchived group together now (`B2553`)."""
    from src.auth_manager_access import shared_auth_manager
    from src.groups import share_a_group
    try:
        auth = shared_auth_manager()
        return share_a_group(auth.account_id(viewer), auth.account_id(person))
    except Exception:  # noqa: BLE001 — unknown is not shared
        return False


def groupmates(viewer: str) -> set:
    """The usernames of everyone who shares an unarchived group with *viewer*
    now, the viewer included: one read for a whole directory page."""
    from src.auth_manager_access import shared_auth_manager
    from src.groups import mates_of
    try:
        auth = shared_auth_manager()
        names = {auth.username_for_id(i) for i in mates_of(auth.account_id(viewer))}
    except Exception:  # noqa: BLE001
        names = set()
    return {n for n in names if n} | ({viewer} if viewer else set())


def may_see(level: str, *, viewer: str, person: str, viewer_is_admin: bool,
            mates: Optional[set] = None) -> bool:
    """Whether *viewer* may read a field at *level* on *person*'s profile.
    *mates* is `groupmates(viewer)` when the caller already has it."""
    if viewer and viewer == person:
        return True
    if level == "everyone":
        return True
    if level == "groups":
        if viewer_is_admin:
            return True
        return person in mates if mates is not None else shares_group(viewer, person)
    if level == "admins":
        return viewer_is_admin
    return False


def from_sign_in(claims: Dict[str, Any], kind: str) -> Dict[str, str]:
    """The profile fields an organization's sign-in supplied: OIDC's standard
    claims, or SAML's common attribute names. A value that is empty, or an
    email the provider says is not verified, is not taken."""
    def first(*keys: str) -> str:
        for key in keys:
            value = claims.get(key)
            if isinstance(value, list):
                value = value[0] if value else ""
            value = " ".join(str(value or "").split())
            if value:
                return value
        return ""
    if kind == "oidc":
        out = {"first_name": first("given_name"), "last_name": first("family_name"),
               "email": "" if claims.get("email_verified") is False else first("email"),
               "display_name": first("name")}
    else:
        out = {"first_name": first("givenName", "urn:oid:2.5.4.42",
                                   "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/givenname"),
               "last_name": first("sn", "surname", "urn:oid:2.5.4.4",
                                  "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/surname"),
               "email": first("mail", "email", "urn:oid:0.9.2342.19200300.100.1.3",
                              "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress"),
               "display_name": first("displayName", "urn:oid:2.16.840.1.113730.3.1.241",
                                     "http://schemas.microsoft.com/identity/claims/displayname")}
    return {k: v for k, v in out.items() if v}


def card(username: str, row: Dict[str, Any], *, viewer: str, viewer_is_admin: bool,
         policy: Dict[str, Any], mates: Optional[set] = None) -> Dict[str, Any]:
    """One person as *viewer* may see them: the username and display name
    always, every other field only where its visibility allows, and the
    account id for an admin."""
    stored = row.get("profile") if isinstance(row.get("profile"), dict) else {}
    vis = effective_visibility(stored, policy)
    out: Dict[str, Any] = {"username": username,
                           "display_name": str(stored.get("display_name") or "")}
    for field in VISIBLE_BY_CHOICE:
        if not may_see(vis[field], viewer=viewer, person=username,
                       viewer_is_admin=viewer_is_admin, mates=mates):
            continue
        if field == "avatar":
            out["has_avatar"] = bool(stored.get("avatar"))
        elif stored.get(field):
            out[field] = str(stored.get(field))
    if viewer_is_admin:
        out["id"] = row.get("id")
    return out


def _matches(person: Dict[str, Any], words: List[str]) -> bool:
    text = " ".join(str(v) for k, v in person.items() if isinstance(v, str) and k != "id").lower()
    return all(w in text for w in words)


def directory(users: Dict[str, Any], *, viewer: str, viewer_is_admin: bool,
              policy: Dict[str, Any], query: str = "", limit: int = 50) -> List[Dict[str, Any]]:
    """Everyone on this Pantheon the viewer may list, as `card` shows them,
    matching every word of *query* in what the viewer may see; by display
    name, then username."""
    words = [w for w in (query or "").lower().split() if w]
    mates = None if viewer_is_admin else groupmates(viewer)
    # `B2553`: a directory set to "groups" lists only the people each asker
    # shares a group with; admins still see everyone.
    only_mates = policy.get("directory") == "groups" and not viewer_is_admin
    people: Iterable = (
        card(name, row, viewer=viewer, viewer_is_admin=viewer_is_admin, policy=policy, mates=mates)
        for name, row in (users or {}).items()
        if isinstance(row, dict) and (not only_mates or name in mates))
    found = [p for p in people if not words or _matches(p, words)]
    found.sort(key=lambda p: ((p.get("display_name") or p["username"]).lower(), p["username"]))
    return found[:max(1, min(int(limit or 50), 200))]


def missing_required(stored: Dict[str, Any], policy: Dict[str, Any]) -> List[str]:
    return [f for f in policy.get("required") or [] if not str(stored.get(f) or "").strip()]


def describe(stored: Dict[str, Any], policy: Dict[str, Any]) -> Dict[str, Any]:
    """What the Account tab needs beside the values: each field's label,
    visibility in force, the widest allowed, whether it is required and
    whether the sign-in locked it."""
    vis = effective_visibility(stored, policy)
    locked = stored.get("locked") if isinstance(stored.get("locked"), list) else []
    widest = policy.get("widest") or {}
    return {"fields": [{"name": f, "label": LABELS[f], "visibility": vis[f],
                        "widest": "everyone" if f == "display_name" else widest.get(f, "everyone"),
                        "required": f in (policy.get("required") or []),
                        "locked": f in locked} for f, _, _ in FIELDS],
            "missing": missing_required(stored, policy),
            "levels": [{"value": v, "label": LEVEL_WORDS[v]} for v in LEVELS]}


def required_or_locked_error(stored: Dict[str, Any], changes: Dict[str, str],
                             policy: Dict[str, Any]) -> Optional[str]:
    """A sentence when a person's change clears a required field or changes
    one their organization's sign-in supplies, else None."""
    locked = stored.get("locked") if isinstance(stored.get("locked"), list) else []
    for field, value in changes.items():
        if field in locked and value != str(stored.get(field) or ""):
            return (f"{LABELS[field]} comes from your organization's sign-in. "
                    "Change it there and it updates here at your next sign-in.")
        if not value and field in (policy.get("required") or []):
            return f"{LABELS[field]} is required on this Pantheon."
    return None

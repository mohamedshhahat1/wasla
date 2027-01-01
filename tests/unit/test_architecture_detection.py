"""Each rule catches what it is for, and leaves the permitted form alone.

A rule that finds nothing looks exactly like a rule that cannot see. These run
every one of them over a few lines of invented code, laid out in the target
structure, so the rules are known to work after the move as well as before it.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from tests.architecture import data_access, imports
from tests.architecture.ownership import Owner, Ownership
from tests.architecture.source import Project, Violation

Rule = Callable[[Project], list[Violation]]

MODELS = {
    "app/modules/contacts/models/contact.py": (
        "class Contact(Base):\n"
        "    __tablename__ = 'contacts'\n"
        "    tenant_id: Mapped[str]\n"
        "    name: Mapped[str]\n"
    ),
}
CONTACTS = "app.modules.contacts"
REPOSITORY = (
    f"from {CONTACTS}.models.contact import Contact\n"
    "class ContactRepository:\n"
    "    async def get(self) -> Contact | None: ...\n"
    "    async def record(self) -> tuple[Contact, bool]: ...\n"
)


def _found(rule: Rule, path: str, source: str, **others: str) -> list[str]:
    files = {name.replace("__", "/") + ".py": text for name, text in others.items()}
    project = Project.of({**MODELS, **files, path: source})
    return [violation.key for violation in rule(project) if violation.where.startswith(path)]


LEADS = "app/modules/leads/services/lead_service.py"
CAMPAIGNS = "app/modules/campaigns/services/campaign_lifecycle.py"

IMPORTS: list[tuple[Rule, str, str, str, str]] = [
    # rule, importing file, forbidden import, permitted import, what defines both
    (
        imports.r1_shared_knows_no_module,
        "app/shared/text/names.py",
        "from app.modules.leads.services.other import thing",
        "from app.shared.text.other import thing",
        "leads",
    ),
    (
        imports.r2_modules_only_look_down,
        LEADS,
        "from app.modules.campaigns.services.other import thing",
        "from app.modules.contacts.services.other import thing",
        "campaigns",
    ),
    (
        imports.r3_modules_know_no_entry_point,
        LEADS,
        "from app.workflows.agent_turn.other import thing",
        "from app.shared.text.other import thing",
        "agent_turn",
    ),
    (
        imports.r4_nothing_inside_imports_the_outer_ring,
        LEADS,
        "from app.modules.leads.schemas.other import thing",
        "from app.modules.leads.services.other import thing",
        "leads",
    ),
    (
        imports.r6_repositories_are_private,
        LEADS,
        "from app.modules.contacts.repositories.other import thing",
        "from app.modules.leads.repositories.other import thing",
        "contacts",
    ),
    (
        imports.r9_workflows_stand_alone,
        "app/workflows/agent_turn/orchestrator.py",
        "from app.workflows.inbound_media.other import thing",
        "from app.workflows.agent_turn.other import thing",
        "inbound_media",
    ),
]


@pytest.mark.parametrize(
    ("rule", "path", "forbidden", "permitted", "named"),
    IMPORTS,
    ids=lambda v: getattr(v, "__name__", ""),
)
@pytest.mark.parametrize("shape", ["top", "lazy", "type_checking", "module"])
def test_an_import_rule(
    rule: Rule, path: str, forbidden: str, permitted: str, named: str, shape: str
) -> None:
    def written(line: str) -> str:
        if shape == "lazy":
            return f"def use():\n    {line}\n    return thing()\n"
        if shape == "type_checking":
            return f"if TYPE_CHECKING:\n    {line}\ndef use() -> thing: ...\n"
        if shape == "module":
            package, _, _ = line.partition(".other")
            return f"{package} import other\ndef use():\n    return other.thing()\n"
        return f"{line}\ndef use():\n    return thing()\n"

    targets = {
        line.split()[1].replace(".", "__"): "def thing(): ...\n" for line in (forbidden, permitted)
    }
    [only] = _found(rule, path, written(forbidden), **targets)
    assert named in only
    assert _found(rule, path, written(permitted), **targets) == []


@pytest.mark.parametrize("folder", ["api/v1", "workers", "bootstrap", "operations"])
def test_a_module_may_not_import_any_kind_of_entry_point(folder: str) -> None:
    path = f"app/{folder}/other.py"
    entry = Ownership(files={path: Owner("entry", "entry")})
    source = f"from app.{folder.replace('/', '.')}.other import thing\nthing()\n"
    project = Project.of(
        {LEADS: source, path: "def thing(): ...\n"},
        # The first two are entry points because the map says so; the last two by path.
        entry if folder in ("api/v1", "workers") else None,
    )
    assert len(imports.r3_modules_know_no_entry_point(project)) == 1


def test_a_module_is_entered_through_public_whether_or_not_it_has_one() -> None:
    service = {"app__modules__contacts__services__other": "def thing(): ...\n"}
    source = f"from {CONTACTS}.services.other import thing\nthing()\n"
    assert len(_found(imports.r5_modules_meet_at_public, LEADS, source, **service)) == 1

    published = {**service, "app__modules__contacts__public": "def thing(): ...\n"}
    assert len(_found(imports.r5_modules_meet_at_public, LEADS, source, **published)) == 1
    through = f"from {CONTACTS}.public import thing\nthing()\n"
    assert _found(imports.r5_modules_meet_at_public, LEADS, through, **published) == []


def test_public_may_re_export_what_it_does_not_define() -> None:
    files = {
        "app__modules__contacts__services__other": "def thing(): ...\n",
        "app__modules__contacts__public": (
            f"from {CONTACTS}.services.other import thing\n__all__ = ['thing']\n"
        ),
    }
    rule = imports.r5_modules_meet_at_public
    through = f"from {CONTACTS}.public import thing\nthing()\n"
    assert _found(rule, LEADS, through, **files) == []
    around = f"from {CONTACTS}.services.other import thing\nthing()\n"
    assert len(_found(rule, LEADS, around, **files)) == 1

    own = {**files, "app__modules__leads__models": f"from {CONTACTS}.public import thing\n"}
    onward = "from app.modules.leads.models import thing\nthing()\n"
    assert _found(rule, LEADS, onward, **own) == []


@pytest.mark.parametrize(
    ("door", "from_a_route", "from_inside"),
    [
        ("dependencies", 0, 1),
        ("rate_limits", 0, 1),
        ("schemas", 0, 1),
        ("api", 1, 1),
        ("services", 1, 1),
    ],
)
def test_only_the_outer_ring_may_use_anothers_outer_ring(
    door: str, from_a_route: int, from_inside: int
) -> None:
    files = {
        f"app__modules__contacts__{door}": "def thing(): ...\n",
        "app__modules__contacts__public": "",
    }
    source = f"from {CONTACTS}.{door} import thing\nthing()\n"
    rule = imports.r5_modules_meet_at_public
    assert len(_found(rule, "app/modules/leads/api.py", source, **files)) == from_a_route
    assert len(_found(rule, LEADS, source, **files)) == from_inside


@pytest.mark.parametrize(
    ("importer", "door", "count"),
    [
        ("models/lead", "models", 0),
        ("models/lead", "rules", 0),
        ("models/lead", "services", 1),
        ("services/lead_service", "models", 1),
    ],
)
def test_only_a_file_of_tables_may_name_anothers_tables_directly(
    importer: str, door: str, count: int
) -> None:
    files = {
        f"app__modules__contacts__{door}__other": "def thing(): ...\n",
        "app__modules__contacts__public": "",
    }
    source = f"from {CONTACTS}.{door}.other import thing\nthing()\n"
    path = f"app/modules/leads/{importer}.py"
    assert len(_found(imports.r5_modules_meet_at_public, path, source, **files)) == count


def test_an_api_folder_inside_admin_is_an_api() -> None:
    assert Ownership.load().of_file("app/modules/billing/admin/api/billing.py").is_outer
    assert not Ownership.load().of_file("app/modules/billing/admin/topup_admin.py").is_outer


def test_a_re_export_does_not_hide_who_defined_it() -> None:
    project = Project.of(
        {
            LEADS: "from app.modules.leads.services import thing\nthing()\n",
            "app/modules/leads/services/__init__.py": (
                "from app.modules.campaigns.services.other import thing\n"
            ),
            "app/modules/campaigns/services/other.py": "def thing(): ...\n",
        }
    )
    [only] = [
        found.key for found in imports.r2_modules_only_look_down(project) if found.where == LEADS
    ]
    assert "app.modules.campaigns.services.other:thing" in only


@pytest.mark.parametrize(
    ("line", "registers"),
    [
        ("import app.db.models", True),
        ("from app.db import models as _registered_tables", True),
        ("from app.db.models import Base", True),
        ("from app.modules.billing.models.billing import Plan", False),
        ("def run():\n    import app.db.models", False),
        ("from app.shared.database.session import Database", False),
    ],
)
def test_only_the_registry_itself_registers(line: str, registers: bool) -> None:
    found = imports.r11_processes_register_every_table({"scripts/x.py": line})
    assert bool(found) is not registers


@pytest.mark.parametrize(
    ("line", "pure"),
    [
        ("from sqlalchemy import select", False),
        ("import httpx", False),
        ("from app.modules.leads.repositories.other import Other", False),
        ("from app.shared.redis import RedisClient", False),
        ("from app.shared.redis import POOL_SIZE", True),
        ("from datetime import UTC", True),
    ],
)
def test_a_rules_file_is_pure(line: str, pure: bool) -> None:
    others = {
        "app__modules__leads__repositories__other": "class Other: ...\n",
        "app__shared__redis": "import redis\nPOOL_SIZE = 5\nclass RedisClient: ...\n",
    }
    found = _found(
        imports.r13_rules_are_pure, "app/modules/leads/rules/scoring.py", f"{line}\n", **others
    )
    assert bool(found) is not pure


@pytest.mark.parametrize(
    ("body", "action"),
    [
        ("async def f(contact: Contact):\n    contact.name = 'x'", "sets contacts.name"),
        ("async def f(rows: list[Contact]):\n    for row in rows:\n        row.name = 'x'", "sets"),
        ("def f(session):\n    session.add(Contact(name='x'))", "creates contacts"),
        ("def f(session):\n    session.execute(update(Contact).values(name='x'))", "updates"),
        ("def f(session):\n    session.execute(insert(Contact))", "inserts"),
        ("async def f(session):\n    c = await session.get(Contact, 1)\n    c.name = 'x'", "sets"),
        (
            "async def f(session):\n    c = (await session.execute(select(Contact))).scalar_one()\n"
            "    await session.delete(c)",
            "deletes contacts",
        ),
        (
            "class S:\n    def __init__(self, session):\n"
            "        self._contacts = ContactRepository(session)\n"
            "    async def f(self):\n        row, new = await self._contacts.record()\n"
            "        row.name = 'x'",
            "sets contacts.name",
        ),
        ("SQL = 'UPDATE contacts SET name = :name'", "raw UPDATE contacts"),
    ],
)
def test_a_write_to_someone_elses_table(body: str, action: str) -> None:
    source = (
        f"from {CONTACTS}.models.contact import Contact\n"
        f"from {CONTACTS}.repositories.contact import ContactRepository\n{body}\n"
    )
    repository = {"app__modules__contacts__repositories__contact": REPOSITORY}
    rule = data_access.r7_only_the_owner_writes_a_table
    found = _found(rule, CAMPAIGNS, source, **repository)
    assert found and all("campaigns -> contacts" in key for key in found)
    assert any(action in key for key in found)
    owner = "app/modules/contacts/services/contact_service.py"
    assert _found(rule, owner, source, **repository) == []


def test_a_write_is_seen_by_what_the_class_is_not_what_the_file_calls_it() -> None:
    rule = data_access.r7_only_the_owner_writes_a_table
    imported = f"from {CONTACTS}.models.contact import Contact as Person\n"
    for body in ("    return Person(name='x')\n", "    person.name = 'x'\n"):
        source = f"{imported}def f(person: Person):\n{body}"
        [found] = _found(rule, CAMPAIGNS, source)
        assert "campaigns -> contacts" in found
    same_name = "class Contact:\n    name: str\ndef f():\n    return Contact()\n"
    assert _found(rule, CAMPAIGNS, same_name) == []


def test_sql_in_a_docstring_is_not_a_write() -> None:
    rule = data_access.r7_only_the_owner_writes_a_table
    source = "def f():\n    {}\n    return 1\n"
    assert _found(rule, CAMPAIGNS, source.format("'DELETE FROM contacts'")) == []
    assert len(_found(rule, CAMPAIGNS, source.format("run('DELETE FROM contacts')"))) == 1


def test_reading_a_column_is_not_a_write() -> None:
    source = (
        f"from {CONTACTS}.models.contact import Contact\n"
        "def f(contact: Contact):\n    name = contact.name\n    contact.nickname = name\n"
    )
    assert _found(data_access.r7_only_the_owner_writes_a_table, CAMPAIGNS, source) == []


@pytest.mark.parametrize(
    ("holder", "where", "reported"),
    [
        ("ContactFinder", "", True),
        ("ContactFinder", ".where(Contact.tenant_id == self._tenant_id)", False),
        ("ContactFinder", ".where(Contact.name == 'x')", True),
        ("PlatformContactRepository", "", False),
        ("StaleContactSweep", "", False),
    ],
)
def test_a_read_across_workspaces(holder: str, where: str, reported: bool) -> None:
    source = (
        f"from {CONTACTS}.models.contact import Contact\nclass {holder}:\n"
        f"    def f(self):\n        return select(Contact){where}\n"
    )
    rule = data_access.r8_reads_across_workspaces_are_named
    path = "app/modules/contacts/repositories/contact.py"
    assert bool(_found(rule, path, source)) is reported
    assert _found(rule, "app/modules/billing/admin/contacts.py", source) == []


@pytest.mark.parametrize(
    ("body", "ends"),
    [
        ("await self._session.commit()", True),
        ("async with released(self._session): ...", True),
        ("savepoint = await s.begin_nested()\n    await savepoint.commit()", False),
        ("await self._session.flush()", False),
    ],
)
def test_only_the_edge_ends_a_transaction(body: str, ends: bool) -> None:
    source = f"async def f(self, s):\n    {body}\n"
    rule = data_access.r10_transactions_end_where_they_began
    assert bool(_found(rule, LEADS, source)) is ends
    assert _found(rule, "app/modules/leads/worker.py", source) == []


def test_settings_are_read_at_the_edge() -> None:
    source = "def f():\n    return get_settings().limit\n"
    rule = data_access.r12_settings_are_read_at_the_edge
    assert len(_found(rule, LEADS, source)) == 1
    assert _found(rule, "app/modules/leads/dependencies.py", source) == []


def test_sql_and_sessions_stay_with_their_owner() -> None:
    rule = data_access.r14_sql_lives_with_its_owner
    query = (
        f"from sqlalchemy import select\nfrom {CONTACTS}.models.contact import Contact\n"
        "def f():\n    return select(Contact)\n"
    )
    [only] = _found(rule, LEADS, query)
    assert "select(Contact)" in only
    assert _found(rule, "app/modules/leads/repositories/lead.py", query) == []

    opens = "async def f(database):\n    async with database.session() as s: ...\n"
    assert _found(rule, LEADS, opens) == [f"{LEADS}::f | opens a session"]
    assert _found(rule, "app/modules/leads/worker.py", opens) == []

"""Ports: a lower module's questions, answered above it (architecture-audit/11, 6.4)."""

from __future__ import annotations

import ast
from collections.abc import Callable

import pytest

from app.bootstrap.wiring import install
from app.shared.ports import Port, PortNotFilledError
from tests.architecture import processes
from tests.architecture.source import ROOT, Project

DATABASE_PROCESSES = sorted(processes.database_processes())


@pytest.fixture
def declared(monkeypatch: pytest.MonkeyPatch) -> list[Port[object]]:
    """A registry of this test's own, so its ports are not the application's."""
    ports: list[Port[object]] = []
    monkeypatch.setattr(Port, "declared", ports)
    return ports


def _one() -> int:
    return 1


def _two() -> int:
    return 2


def test_a_port_answers_with_its_implementation(declared: list[Port[object]]) -> None:
    port: Port[Callable[[], int]] = Port("lower.count")
    port.fill(_one)
    assert declared == [port]
    assert port()() == 1


def test_an_empty_port_says_which_one_it_is(declared: list[Port[object]]) -> None:
    port: Port[Callable[[], int]] = Port("lower.count")
    with pytest.raises(PortNotFilledError, match=r"lower\.count"):
        port()


def test_an_empty_port_stops_the_process(declared: list[Port[object]]) -> None:
    Port[Callable[[], int]]("lower.count")
    with pytest.raises(PortNotFilledError, match=r"lower\.count"):
        install()


def test_a_port_is_filled_twice_only_with_the_same_thing(declared: list[Port[object]]) -> None:
    """`create_app` runs many times in one process; two answers would be a mistake."""
    port: Port[Callable[[], int]] = Port("lower.count")
    port.fill(_one)
    port.fill(_one)
    with pytest.raises(RuntimeError, match=r"lower\.count"):
        port.fill(_two)


def test_every_declared_port_is_filled() -> None:
    install()
    install()
    assert [port.name for port in Port.declared if not port.is_filled] == []


def test_a_port_is_named_after_the_place_that_declares_it() -> None:
    """The name is all a failed start says, so it has to lead somewhere."""
    written = {
        f"{path.split('/')[2]}.{node.target.id}": ast.unparse(node.value.args[0])
        for path, file in Project.load().files.items()
        if path.startswith(("app/modules/", "app/workflows/")) and path.endswith("/ports.py")
        for node in file.tree.body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and isinstance(node.value, ast.Call)
        and ast.unparse(node.value.func) == "Port"
    }
    assert written == {name: repr(name) for name in written}
    assert sorted(port.name for port in Port.declared) == sorted(written)


def test_only_the_wiring_fills_a_port() -> None:
    filling = {
        path
        for path, file in Project.load().files.items()
        for node in ast.walk(file.tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "fill"
    }
    assert filling <= {"app/bootstrap/wiring.py"}


@pytest.mark.parametrize("path", DATABASE_PROCESSES)
def test_a_process_that_reaches_a_port_installs_them_all(path: str) -> None:
    if path in processes.ASKS_NO_PORT or not processes.reaches_a_port(path):
        return
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    assert processes.installs_ports(
        tree
    ), f"{path} can reach a port and never calls app.bootstrap.wiring.install()."

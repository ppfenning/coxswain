from __future__ import annotations

import pytest

from harness import network_fault

OUTAGE = ("routing: git fetch origin in the coxswain checkout exited 128: "
          "fatal: unable to access the forge: Could not resolve host")


@pytest.mark.parametrize("output", [
    OUTAGE,
    "fatal: unable to access 'https://forge.example/app.git/': Could not resolve host: forge.example",
    "ssh: Temporary failure in name resolution",
    "ssh: Could not resolve hostname forge: Name or service not known",
    "fatal: unable to connect: Connection refused",
    "ssh: connect to host forge port 22: Connection timed out",
    "fatal: unable to access 'https://forge.example/app.git/': Failed to connect to forge.example port 443",
    "fatal: unable to access 'https://forge.example/app.git/': Operation timed out after 300000 milliseconds",
    "ssh: connect to host forge port 22: Network is unreachable",
    "fatal: unable to access 'https://forge.example/app.git/': Connection reset by peer",
    "ssh: connect to host forge port 22: No route to host",
    "ssh: connect to host forge port 22: Connection refused",
    "could not resolve host: forge.example",
])
def test_a_network_failure_line_classifies_true(output):
    assert network_fault.is_network_error(output)


@pytest.mark.parametrize("output", [
    "fatal: unable to access 'https://forge.example/app.git/': The requested URL returned error: 403",
    "fatal: unable to access 'https://forge.example/app.git/': SSL certificate problem: unable to get local issuer certificate",
    "fatal: Authentication failed for 'https://forge.example/app.git/'",
    "the launch exited 2: routing: no initiative.md at work/ship/initiative.md",
    "",
])
def test_a_real_fault_line_classifies_false(output):
    assert not network_fault.is_network_error(output)

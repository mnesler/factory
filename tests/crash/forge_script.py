"""Scripted model for forge daemon tests (imported by the daemon via PYTHONPATH)."""

from factory.testing import finish, happy_path, node_of


def script(role, messages, info):
    if role == "codergen" and node_of(info) == "Plan":
        return finish(info, tasks=["implement add"], build="pytest",
                      criteria=[{"id": "AC1", "text": "add returns the sum of two integers", "source": "human"}])
    return happy_path(role, messages, info)

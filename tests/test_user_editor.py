from tahmeed.models.user import User
from tahmeed.ui.admin.users_tab import _can_change_role, _editable_roles


def _user(role: str) -> User:
    return User(username=role, password_hash="", role=role, full_name=role.title())


def test_add_user_roles_are_own_level_and_below_never_admin() -> None:
    # Mirrors backend assignable_roles(): nobody can grant admin in the app.
    assert _editable_roles(None, "admin") == ["cashier", "accountant"]
    assert _editable_roles(None, "accountant") == ["cashier", "accountant"]
    assert _editable_roles(None, "cashier") == ["cashier"]


def test_admin_role_is_preserved_when_editing_admin() -> None:
    admin = _user("admin")
    # Current role stays listed so an unchanged save works, but it is locked.
    assert "admin" in _editable_roles(admin, "admin")
    assert _can_change_role(admin, "admin") is False
    assert _can_change_role(admin, "accountant") is False
    assert _can_change_role(_user("cashier"), "accountant") is True
    assert _can_change_role(_user("accountant"), "cashier") is False
    assert _can_change_role(None, "admin") is True

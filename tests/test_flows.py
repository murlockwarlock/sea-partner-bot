"""
Тесты сценариев FSM-потоков:
Проверяем что каждый пользовательский сценарий работает от начала до конца,
и что потоки не пересекаются.
"""

import pytest
import re
from pathlib import Path
from collections import defaultdict


HANDLERS_DIR = Path(__file__).parent.parent / "bot" / "handlers"
STATES_FILE = Path(__file__).parent.parent / "bot" / "states.py"


def _read_file(path) -> str:
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _get_all_state_groups() -> dict[str, list[str]]:
    """Парсит states.py и возвращает {GroupName: [state1, state2, ...]}."""
    source = _read_file(STATES_FILE)
    groups = {}
    current_group = None

    for line in source.splitlines():
        # class AddPartner(StatesGroup):
        m = re.match(r'^class (\w+)\(StatesGroup\):', line)
        if m:
            current_group = m.group(1)
            groups[current_group] = []
            continue
        # state_name = State()
        if current_group:
            m = re.match(r'^\s+(\w+)\s*=\s*State\(\)', line)
            if m:
                groups[current_group].append(m.group(1))
            elif line.strip() and not line.strip().startswith('#') and not line.strip().startswith('"""'):
                # Конец класса
                if not line.startswith(' ') and not line.startswith('\t'):
                    current_group = None

    return groups


def _find_state_transitions(filepath: str) -> list[dict]:
    """
    Ищет все set_state() вызовы и update_data() вызовы в файле.
    Возвращает список переходов.
    """
    source = _read_file(filepath)
    transitions = []
    for i, line in enumerate(source.splitlines(), 1):
        # set_state
        m = re.search(r'set_state\((\w+\.\w+)\)', line)
        if m:
            transitions.append({
                'line': i,
                'type': 'set_state',
                'target': m.group(1),
            })
        # update_data
        m = re.search(r'update_data\((.+?)\)', line)
        if m:
            transitions.append({
                'line': i,
                'type': 'update_data',
                'args': m.group(1),
            })
    return transitions


class TestStateGroupCompleteness:
    """Проверяем что все состояния из states.py используются в хендлерах."""

    def test_all_states_have_handlers(self):
        """Каждое состояние из StatesGroup должно иметь хотя бы один хендлер."""
        groups = _get_all_state_groups()

        # Собираем все упоминания состояний в хендлерах
        all_handler_source = ""
        for f in HANDLERS_DIR.glob("*.py"):
            if f.name != "__init__.py":
                all_handler_source += _read_file(str(f))

        unused_states = []
        for group, states in groups.items():
            for state in states:
                full_state = f"{group}.{state}"
                if full_state not in all_handler_source:
                    unused_states.append(full_state)

        assert not unused_states, (
            f"Состояния определены в states.py, но не используются в хендлерах:\n" +
            "\n".join(f"  - {s}" for s in unused_states)
        )


class TestFlowIntegrity:
    """Проверяем целостность каждого пользовательского потока."""

    def _get_flow_handlers(self, group_name: str) -> list[dict]:
        """Ищет все хендлеры связанные с данной StatesGroup."""
        handlers = []
        for f in HANDLERS_DIR.glob("*.py"):
            if f.name == "__init__.py":
                continue
            source = _read_file(str(f))
            for i, line in enumerate(source.splitlines(), 1):
                if f"{group_name}." in line:
                    handlers.append({
                        'file': f.name,
                        'line': i,
                        'content': line.strip(),
                    })
        return handlers

    def test_add_location_flow(self):
        """Поток 'Добавление локации': location:add -> enter_name -> enter_emoji -> save."""
        groups = _get_all_state_groups()
        assert "AddLocation" in groups
        assert "enter_name" in groups["AddLocation"]
        assert "enter_emoji" in groups["AddLocation"]

        handlers = self._get_flow_handlers("AddLocation")
        assert len(handlers) >= 4, (
            f"AddLocation поток: слишком мало хендлеров ({len(handlers)})"
        )

    def test_add_partner_flow(self):
        """Поток 'Добавление партнёра' проходит через все шаги."""
        groups = _get_all_state_groups()
        assert "AddPartner" in groups
        expected_states = [
            "choose_location", "choose_package", "enter_username",
            "enter_telegram_id", "enter_start_date", "enter_end_date",
            "enter_position"
        ]
        for state in expected_states:
            assert state in groups["AddPartner"], (
                f"Состояние {state} отсутствует в AddPartner"
            )

    def test_add_package_flow(self):
        """Поток 'Добавление пакета'."""
        groups = _get_all_state_groups()
        assert "AddPackage" in groups
        expected_states = [
            "choose_location", "enter_name", "enter_emoji",
            "enter_header", "enter_footer"
        ]
        for state in expected_states:
            assert state in groups["AddPackage"], (
                f"Состояние {state} отсутствует в AddPackage"
            )

    def test_bind_post_flow(self):
        """Поток 'Привязка поста'."""
        groups = _get_all_state_groups()
        assert "BindPost" in groups

    def test_edit_template_flow(self):
        """Поток 'Редактирование шаблона'."""
        groups = _get_all_state_groups()
        assert "EditTemplate" in groups
        assert "confirm_apply" in groups["EditTemplate"]


class TestDestructiveOperationSafety:
    """
    Деструктивные операции (удаление) ОБЯЗАНЫ быть защищены 
    FSM-состоянием, чтобы предотвратить случайные срабатывания.
    """

    def _check_handler_has_state(self, callback_data_pattern: str) -> bool:
        """Проверяет что хендлер с данным callback_data имеет state filter."""
        for f in HANDLERS_DIR.glob("*.py"):
            if f.name == "__init__.py":
                continue
            source = _read_file(str(f))
            for line in source.splitlines():
                if callback_data_pattern in line and "@router.callback_query" in line:
                    # Проверяем есть ли state filter (не F. и не lambda)
                    args = line.split("(", 1)[1].rsplit(")", 1)[0]
                    has_state = bool(re.search(r'\b[A-Z]\w+\.\w+', args))
                    if has_state:
                        return True
        return False

    def test_delete_location_protected(self):
        """Удаление локации должно быть защищено состоянием."""
        assert self._check_handler_has_state("del_loc_confirm:"), (
            "Хендлер удаления локации (del_loc_confirm:) "
            "не защищён FSM-состоянием!"
        )

    def test_delete_package_protected(self):
        """Удаление пакета должно быть защищено состоянием."""
        assert self._check_handler_has_state("del_pkg_confirm:"), (
            "Хендлер удаления пакета (del_pkg_confirm:) "
            "не защищён FSM-состоянием!"
        )

    def test_delete_partner_protected(self):
        """Удаление партнёра должно быть защищено состоянием."""
        assert self._check_handler_has_state("del_confirm:"), (
            "Хендлер удаления партнёра (del_confirm:) "
            "не защищён FSM-состоянием!"
        )

    def test_delete_admin_protected(self):
        """Удаление администратора должно быть защищено состоянием."""
        assert self._check_handler_has_state("admin_del:"), (
            "Хендлер удаления администратора (admin_del:) "
            "не защищён FSM-состоянием!"
        )

    def test_delete_media_protected(self):
        """Удаление медиа должно быть защищено состоянием."""
        assert self._check_handler_has_state("dm_confirm:"), (
            "Хендлер удаления медиа (dm_confirm:) "
            "не защищён FSM-состоянием!"
        )

    def test_unbind_post_protected(self):
        """Отвязка поста должна быть защищена состоянием."""
        assert self._check_handler_has_state("unbind_post:"), (
            "Хендлер отвязки поста (unbind_post:) "
            "не защищён FSM-состоянием!"
        )

    def test_unbind_package_protected(self):
        """Отвязка пакета от поста должна быть защищена состоянием."""
        assert self._check_handler_has_state("loc_unbind_pkg_do:"), (
            "Хендлер отвязки пакета от поста (loc_unbind_pkg_do:) "
            "не защищён FSM-состоянием!"
        )


class TestDataKeysSafety:
    """
    Проверяем что критические ключи FSM data доступны безопасно,
    либо что для каждого data['key'] есть гарантированный update_data(key=...).
    """

    def _find_unsafe_accesses(self, filepath: str) -> list[dict]:
        """Ищет data['key'] доступы без .get()."""
        results = []
        source = _read_file(filepath)
        for i, line in enumerate(source.splitlines(), 1):
            for m in re.finditer(r'data\["(\w+)"\]', line):
                key = m.group(1)
                results.append({'line': i, 'key': key, 'code': line.strip()})
        return results

    def test_all_data_keys_have_update_data(self):
        """
        Каждый data['key'] должен иметь соответствующий 
        update_data(key=...) в том же файле.
        """
        critical_keys = {
            "package_id", "location_id", "partner_id",
            "start_date", "end_date", "channel_id", "message_id",
        }

        for f in HANDLERS_DIR.glob("*.py"):
            if f.name == "__init__.py":
                continue
            source = _read_file(str(f))
            accesses = self._find_unsafe_accesses(str(f))

            for a in accesses:
                if a['key'] in critical_keys:
                    # Проверяем что update_data(key=...) есть в файле
                    update_pattern = f"update_data({a['key']}="
                    assert update_pattern in source, (
                        f"KeyError риск: data[\"{a['key']}\"] в "
                        f"{f.name}:{a['line']} "
                        f"без update_data в этом файле.\n"
                        f"Код: {a['code']}"
                    )

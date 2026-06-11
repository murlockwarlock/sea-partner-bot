"""
Тесты маршрутизации: проверяем что все хендлеры имеют правильную привязку к FSM-состояниям
и что нет конфликтов callback_data между разными потоками.

Этот тестовый файл выявляет баги класса "skip handler without state binding" —
когда обработчик перехватывает callback из чужого потока.
"""

import ast
import os
import re
import pytest
from pathlib import Path
from collections import defaultdict

HANDLERS_DIR = Path(__file__).parent.parent / "bot" / "handlers"


def _get_handler_files():
    """Возвращает все .py файлы из handlers/."""
    return list(HANDLERS_DIR.glob("*.py"))


def _parse_handlers(filepath: str) -> list[dict]:
    """
    Парсит все хендлеры из файла, возвращает список словарей:
    {
        'file': str,
        'line': int,
        'name': str,
        'type': 'message' | 'callback_query',
        'has_state_filter': bool,
        'callback_data_pattern': str | None,  # для callback_query
        'state_filter': str | None,
        'raw_decorator': str,
    }
    """
    with open(filepath, "r", encoding="utf-8") as f:
        source = f.read()
    lines = source.splitlines()

    handlers = []
    i = 0
    while i < len(lines):
        line = lines[i].strip()

        # Ищем декораторы @router.callback_query(...) и @router.message(...)
        match = re.match(r'@router\.(callback_query|message)\((.+)\)', line)
        if match:
            handler_type = match.group(1)
            args_str = match.group(2)

            # Определяем имя функции (следующая строка)
            func_name = ""
            for j in range(i + 1, min(i + 5, len(lines))):
                func_match = re.match(r'(?:async )?def (\w+)', lines[j].strip())
                if func_match:
                    func_name = func_match.group(1)
                    break

            # Определяем есть ли привязка к FSM-состоянию
            has_state = False
            state_filter = None
            # Ищем паттерн StateName.state_name или Command(
            state_match = re.search(r'(\w+\.\w+)', args_str)
            if state_match:
                token = state_match.group(1)
                # Исключаем F.data, F.photo и т.п.
                if not token.startswith("F.") and not token.startswith("Command"):
                    has_state = True
                    state_filter = token

            # Также проверяем Command(...) как валидный фильтр
            if "Command(" in args_str:
                has_state = True
                state_filter = "Command"

            # Определяем callback_data pattern
            callback_data = None
            if handler_type == "callback_query":
                # F.data == "..." или F.data.startswith("...")
                eq_match = re.search(r'F\.data\s*==\s*["\'](.+?)["\']', args_str)
                sw_match = re.search(r'F\.data\.startswith\(["\'](.+?)["\']\)', args_str)
                if eq_match:
                    callback_data = eq_match.group(1)
                elif sw_match:
                    callback_data = f"{sw_match.group(1)}*"

                # lambda с c.data == "..."
                lambda_match = re.search(r'c\.data\s*==\s*["\'](.+?)["\']', args_str)
                if lambda_match:
                    callback_data = lambda_match.group(1)

            handlers.append({
                'file': str(filepath),
                'line': i + 1,
                'name': func_name,
                'type': handler_type,
                'has_state_filter': has_state,
                'callback_data_pattern': callback_data,
                'state_filter': state_filter,
                'raw_decorator': line,
            })
        i += 1

    return handlers


def _get_all_handlers():
    """Собирает все хендлеры из всех файлов."""
    all_handlers = []
    for f in _get_handler_files():
        if f.name == "__init__.py":
            continue
        all_handlers.extend(_parse_handlers(str(f)))
    return all_handlers


# ══════════════════════════════════════════════════════════════════
# ТЕСТЫ
# ══════════════════════════════════════════════════════════════════


class TestCallbackRouting:
    """Тесты для проверки правильности маршрутизации callback_query."""

    def test_skip_handlers_have_state_binding(self):
        """
        КРИТИЧЕСКИЙ ТЕСТ: все обработчики callback_data == 'skip'
        должны иметь привязку к FSM-состоянию.
        
        Баг-история: skip handler в partners.py без состояния перехватывал
        кнопку 'Пропустить' из потока добавления локации (admin.py).
        """
        handlers = _get_all_handlers()
        skip_handlers = [
            h for h in handlers
            if h['type'] == 'callback_query' and h['callback_data_pattern'] == 'skip'
        ]

        for h in skip_handlers:
            assert h['has_state_filter'], (
                f"КРИТИЧЕСКИЙ БАГ: skip handler '{h['name']}' в "
                f"{os.path.basename(h['file'])}:{h['line']} "
                f"НЕ привязан к FSM-состоянию!\n"
                f"Декоратор: {h['raw_decorator']}\n"
                f"Это вызовет перехват кнопки 'Пропустить' из ДРУГИХ потоков!"
            )

    def test_cancel_handlers_have_state_binding_or_unique_data(self):
        """
        Все обработчики 'cancel' должны быть привязаны к состоянию
        или иметь уникальный callback_data.
        """
        handlers = _get_all_handlers()
        cancel_handlers = [
            h for h in handlers
            if h['type'] == 'callback_query' and h['callback_data_pattern'] == 'cancel'
        ]

        # Допускается ОДИН глобальный cancel handler (в menu.py)
        global_cancel = [h for h in cancel_handlers if not h['has_state_filter']]
        assert len(global_cancel) <= 1, (
            f"Найдено {len(global_cancel)} глобальных cancel handler'ов "
            f"(максимум 1 допускается):\n" +
            "\n".join(f"  {os.path.basename(h['file'])}:{h['line']} {h['name']}"
                      for h in global_cancel)
        )

    def test_no_generic_callback_data_without_state(self):
        """
        Обработчики с 'общими' callback_data (skip, cancel, confirm, yes, no)
        ОБЯЗАНЫ иметь привязку к FSM-состоянию, чтобы не перехватывать
        кнопки из других потоков.
        """
        GENERIC_DATA = {"skip", "confirm", "yes", "no"}
        handlers = _get_all_handlers()

        violations = []
        for h in handlers:
            if (h['type'] == 'callback_query'
                    and h['callback_data_pattern'] in GENERIC_DATA
                    and not h['has_state_filter']):
                violations.append(h)

        assert not violations, (
            "Обработчики с generic callback_data БЕЗ привязки к состоянию:\n" +
            "\n".join(
                f"  {os.path.basename(h['file'])}:{h['line']} "
                f"handler={h['name']} data={h['callback_data_pattern']}"
                for h in violations
            )
        )


class TestCallbackConflicts:
    """Проверяем что нет конфликтов callback_data между разными потоками."""

    def test_no_duplicate_stateless_callback_data(self):
        """
        Два обработчика с одинаковым callback_data БЕЗ привязки к состоянию
        = конфликт. Выиграет тот чей роутер зарегистрирован первым.
        """
        handlers = _get_all_handlers()

        # Группируем stateless callback handlers по callback_data
        stateless = defaultdict(list)
        for h in handlers:
            if (h['type'] == 'callback_query'
                    and h['callback_data_pattern']
                    and not h['has_state_filter']):
                stateless[h['callback_data_pattern']].append(h)

        conflicts = {
            data: hs for data, hs in stateless.items()
            if len(hs) > 1
        }

        assert not conflicts, (
            "Конфликты callback_data (несколько stateless handler'ов "
            "на одну и ту же data):\n" +
            "\n".join(
                f"  data='{data}':\n" +
                "\n".join(
                    f"    {os.path.basename(h['file'])}:{h['line']} {h['name']}"
                    for h in hs
                )
                for data, hs in conflicts.items()
            )
        )

    def test_same_state_no_duplicate_data(self):
        """
        Два обработчика в одном состоянии с одинаковым callback_data = конфликт.
        """
        handlers = _get_all_handlers()
        by_state_and_data = defaultdict(list)

        for h in handlers:
            if (h['type'] == 'callback_query'
                    and h['state_filter']
                    and h['callback_data_pattern']):
                key = (h['state_filter'], h['callback_data_pattern'])
                by_state_and_data[key].append(h)

        conflicts = {
            key: hs for key, hs in by_state_and_data.items()
            if len(hs) > 1
        }

        assert not conflicts, (
            "Конфликты: одинаковые state+callback_data:\n" +
            "\n".join(
                f"  state={key[0]} data='{key[1]}':\n" +
                "\n".join(
                    f"    {os.path.basename(h['file'])}:{h['line']} {h['name']}"
                    for h in hs
                )
                for key, hs in conflicts.items()
            )
        )


class TestStateDataAccess:
    """
    Проверяем что data["key"] вызовы защищены от KeyError.
    Все потоки с package_id, location_id и т.п. должны гарантировать
    что данные были заданы на предыдущем шаге.
    """

    def _find_data_key_accesses(self, filepath: str) -> list[dict]:
        """Ищет все data["key"] и data.get("key") в файле."""
        accesses = []
        with open(filepath, "r", encoding="utf-8") as f:
            for line_num, line in enumerate(f, 1):
                # data["key"]
                for m in re.finditer(r'data\["(\w+)"\]', line):
                    accesses.append({
                        'file': filepath,
                        'line': line_num,
                        'key': m.group(1),
                        'safe': False,
                        'code': line.strip(),
                    })
                # data.get("key") — безопасный доступ
                for m in re.finditer(r'data\.get\("(\w+)"', line):
                    accesses.append({
                        'file': filepath,
                        'line': line_num,
                        'key': m.group(1),
                        'safe': True,
                        'code': line.strip(),
                    })
        return accesses

    def test_critical_keys_exist_in_flow(self):
        """
        Проверяем что каждый unsafe data["package_id"] вызов
        находится в хендлере, который гарантированно имеет этот ключ
        через предыдущий шаг FSM.
        """
        # Этот тест — структурный. Проверяем что все update_data(package_id=...)
        # вызовы существуют и предшествуют data["package_id"] в том же потоке.
        critical_keys = ["package_id", "location_id", "partner_id"]

        for handler_file in _get_handler_files():
            if handler_file.name == "__init__.py":
                continue
            accesses = self._find_data_key_accesses(str(handler_file))
            unsafe = [a for a in accesses
                      if not a['safe'] and a['key'] in critical_keys]

            # Проверяем что для каждого unsafe доступа существует
            # update_data с этим ключом в том же файле
            with open(handler_file, "r") as f:
                source = f.read()
            for a in unsafe:
                update_pattern = f'update_data({a["key"]}='
                assert update_pattern in source, (
                    f"Потенциальный KeyError: data[\"{a['key']}\"] в "
                    f"{handler_file.name}:{a['line']} "
                    f"но нигде в файле не вызывается "
                    f"state.update_data({a['key']}=...)\n"
                    f"Код: {a['code']}"
                )


class TestMessageHandlerStateBindings:
    """Проверяем что все message handler'ы привязаны к FSM-состоянию или Command."""

    def test_all_message_handlers_have_filter(self):
        """
        Каждый message handler ОБЯЗАН иметь либо FSM-состояние, 
        либо Command фильтр. Без этого handler перехватит ЛЮБЫЕ 
        текстовые сообщения.
        """
        handlers = _get_all_handlers()
        message_handlers = [
            h for h in handlers if h['type'] == 'message'
        ]

        violations = [
            h for h in message_handlers
            if not h['has_state_filter']
        ]

        assert not violations, (
            "Message handler'ы БЕЗ привязки к состоянию/команде:\n" +
            "\n".join(
                f"  {os.path.basename(h['file'])}:{h['line']} {h['name']}: "
                f"{h['raw_decorator']}"
                for h in violations
            )
        )

    def test_message_handler_states_are_unique(self):
        """Один FSM-state не должен обрабатываться в двух разных роутерах."""
        handlers = [
            h for h in _get_all_handlers()
            if h["type"] == "message" and h["state_filter"]
            and h["state_filter"] != "Command"
        ]
        by_state = defaultdict(list)
        for handler in handlers:
            by_state[handler["state_filter"]].append(handler)
        duplicates = {
            state: items for state, items in by_state.items()
            if len(items) > 1
        }
        assert not duplicates, "\n".join(
            f"{state}: "
            + ", ".join(
                f"{os.path.basename(item['file'])}:{item['line']} {item['name']}"
                for item in items
            )
            for state, items in duplicates.items()
        )


class TestRouterRegistrationOrder:
    """Проверяем порядок регистрации роутеров в main.py."""

    def test_main_has_all_routers(self):
        """Все файлы хендлеров должны быть зарегистрированы в main.py."""
        main_path = Path(__file__).parent.parent / "main.py"
        with open(main_path, "r") as f:
            main_source = f.read()

        handler_files = [
            f.stem for f in _get_handler_files()
            if f.name not in ("__init__.py",)
        ]

        for handler_name in handler_files:
            assert f"{handler_name}.router" in main_source or \
                   f"from bot.handlers import" in main_source, (
                f"Роутер {handler_name} не зарегистрирован в main.py!"
            )


class TestSkipButtonScenarios:
    """
    Регрессионные тесты для конкретного бага:
    кнопка 'Пропустить' в потоке 'Добавление локации' 
    перехватывалась потоком 'Добавление партнёра'.
    """

    def test_location_skip_handler_is_state_bound(self):
        """AddLocation.enter_emoji skip handler должен быть привязан к состоянию."""
        handlers = _get_all_handlers()
        location_skip = [
            h for h in handlers
            if h['type'] == 'callback_query'
            and h['callback_data_pattern'] == 'skip'
            and h['state_filter']
            and 'AddLocation' in h['state_filter']
        ]
        assert len(location_skip) >= 1, (
            "Не найден skip handler для AddLocation.enter_emoji"
        )

    def test_partner_skip_handler_is_state_bound(self):
        """AddPartner skip handler должен быть привязан к состоянию."""
        handlers = _get_all_handlers()
        partner_skip = [
            h for h in handlers
            if h['type'] == 'callback_query'
            and h['callback_data_pattern'] == 'skip'
            and h['state_filter']
            and 'AddPartner' in h['state_filter']
        ]
        assert len(partner_skip) >= 1, (
            "Не найден skip handler для AddPartner с привязкой к состоянию"
        )

    def test_package_skip_handlers_are_state_bound(self):
        """AddPackage skip handlers должны быть привязаны к состояниям."""
        handlers = _get_all_handlers()
        package_skip = [
            h for h in handlers
            if h['type'] == 'callback_query'
            and h['callback_data_pattern'] == 'skip'
            and h['state_filter']
            and 'AddPackage' in h['state_filter']
        ]
        # AddPackage имеет 3 skip: emoji, header, footer
        assert len(package_skip) >= 3, (
            f"Найдено только {len(package_skip)} skip handler'ов для AddPackage "
            f"(ожидается минимум 3: emoji, header, footer)"
        )

    def test_all_skip_handlers_have_unique_states(self):
        """Каждый skip handler должен быть в уникальном состоянии."""
        handlers = _get_all_handlers()
        skip_handlers = [
            h for h in handlers
            if h['type'] == 'callback_query'
            and h['callback_data_pattern'] == 'skip'
        ]

        states = [h['state_filter'] for h in skip_handlers]
        # Все должны иметь состояние
        assert all(s is not None for s in states), (
            "Есть skip handler'ы без привязки к состоянию!"
        )
        # Все состояния должны быть уникальны
        assert len(states) == len(set(states)), (
            f"Дублирующиеся состояния у skip handler'ов: {states}"
        )

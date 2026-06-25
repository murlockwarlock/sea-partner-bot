from aiogram.fsm.state import State, StatesGroup


class AddPartner(StatesGroup):
    choose_location = State()
    choose_package = State()
    enter_username = State()
    enter_telegram_id = State()
    enter_start_date = State()
    enter_end_date = State()
    enter_position = State()


class UpdateStartDate(StatesGroup):
    choose_location = State()
    choose_package = State()
    choose_partner = State()
    enter_new_date = State()


class PartnerAppearance(StatesGroup):
    choose_location = State()
    choose_package = State()
    choose_partner = State()
    menu = State()
    enter_emoji = State()
    enter_text = State()
    enter_username = State()


class BotSettings(StatesGroup):
    enter_log_chat = State()
    enter_notification_chat = State()
    enter_verified_months = State()
    enter_verified_removal_days = State()


class MovePartner(StatesGroup):
    choose_location = State()
    choose_package = State()
    choose_partner = State()
    enter_position = State()


class DeletePartner(StatesGroup):
    choose_location = State()
    choose_package = State()
    choose_partner = State()
    confirm = State()


class AddLocation(StatesGroup):
    enter_name = State()
    enter_emoji = State()


class AddPackage(StatesGroup):
    choose_location = State()
    enter_name = State()
    enter_emoji = State()
    enter_header = State()
    enter_footer = State()


class EditTemplate(StatesGroup):
    choose_location = State()
    choose_package = State()
    choose_part = State()
    enter_text = State()
    confirm_apply = State()   # предпросмотр → подтверждение


class BindPost(StatesGroup):
    choose_location = State()
    choose_package = State()
    enter_package_id = State()
    enter_link = State()      # ссылка на пост или ручной ввод
    enter_channel = State()
    enter_message_id = State()
    confirm_media = State()   # есть ли медиа в посте?


class BindLocationPost(StatesGroup):
    enter_link = State()


class UnbindPost(StatesGroup):
    choose_location = State()
    choose_package = State()
    choose_post = State()
    confirm = State()


class FindPost(StatesGroup):
    enter_link = State()


class ManageAdmins(StatesGroup):
    enter_admin_id_or_link = State()
    confirm_remove = State()


class ManageAccounts(StatesGroup):
    enter_session_name = State()
    enter_api_id = State()
    enter_api_hash = State()
    enter_phone = State()
    enter_code = State()
    enter_2fa = State()


class AddMedia(StatesGroup):
    choose_location = State()
    choose_package = State()
    receive_media = State()


class DeleteMedia(StatesGroup):
    choose_location = State()
    choose_package = State()
    choose_media = State()
    confirm = State()


class ViewHistory(StatesGroup):
    choose_location = State()
    choose_package = State()
    browse = State()


class DeleteLocation(StatesGroup):
    choose_location = State()
    confirm = State()


class DeletePackage(StatesGroup):
    choose_location = State()
    choose_package = State()
    confirm = State()

class SetPackageAdmin(StatesGroup):
    choose_location = State()
    choose_package = State()
    enter_admin_id = State()
    enter_location_admin_id = State()

class MovePackage(StatesGroup):
    choose_location_from = State()
    choose_package = State()
    choose_location_to = State()


class EditPackageAutoText(StatesGroup):
    enter_text = State()


class ToggleHiddenPartner(StatesGroup):
    choose_location = State()
    choose_partner = State()
    hide_partner = State()
    search_hidden = State()


class UnbindPackageFromLocation(StatesGroup):
    confirm = State()

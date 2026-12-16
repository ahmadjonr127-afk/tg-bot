from __future__ import annotations

from dataclasses import dataclass

SUPPORTED_LANGS: tuple[str, ...] = ("ru", "uz", "en")

BTN_ADMIN = "🛠 Админ-панель"


@dataclass(frozen=True, slots=True)
class LocaleBundle:
    code: str
    label: str

    # Reply Keyboard Menu Buttons
    btn_buy_stars: str
    btn_buy_premium: str
    btn_media_hub: str
    btn_movies: str
    btn_profile: str
    btn_language: str
    btn_rate: str
    btn_orders: str
    btn_help: str

    # General / Start / Help
    welcome_text: str
    help_text: str
    media_hub_prompt: str

    # Language & Profile / Simple Registration
    choose_language_title: str
    language_saved: str
    profile_registered_card: str
    profile_unregistered_prompt: str
    btn_share_contact: str
    btn_confirm_my_username: str
    btn_update_account: str
    btn_back_menu: str
    registration_success: str
    registration_invalid_account: str

    # Media Downloader / Shazam / Music / Lyrics
    status_downloading_video: str
    status_downloading_audio: str
    status_extracting_audio: str
    status_recognizing: str
    status_searching: str
    status_fetching_lyrics: str
    status_making_circle: str
    already_processing: str
    callback_expired: str
    circle_sent_dm: str
    circle_open_bot_hint: str
    circle_choose_style: str
    circle_choose_style_inline: str
    video_caption: str
    audio_caption: str
    shazam_result_caption: str
    search_results_header: str
    search_no_results: str
    query_too_short: str
    lyrics_header: str
    lyrics_not_found: str
    similar_results_header: str

    # Inline Buttons (Media & Lyrics)
    btn_recognize_music: str
    btn_download_audio_from_video: str
    btn_fallback_mp3: str
    btn_download_full_mp3: str
    btn_open_shazam: str
    btn_lyrics: str
    btn_make_circle: str
    btn_similar_tracks: str
    btn_circle_plain: str
    btn_circle_vinyl: str
    btn_search_lyrics_bottom: str
    btn_more_tracks: str
    btn_prev_page: str
    btn_inline_search: str
    btn_inline_music: str
    btn_inline_movies: str

    # Inline Mode Texts
    inline_music_hint_title: str
    inline_music_hint_desc: str
    inline_movie_hint_title: str
    inline_movie_hint_desc: str
    inline_btn_download_mp3: str
    inline_btn_movie_details: str
    inline_movies_switch_btn: str
    inline_music_switch_btn: str
    inline_sent_to_dm: str

    # Movies Prep (Kinopoisk / IMDb)
    movies_prompt: str
    movies_searching: str
    movies_results_header: str
    movies_no_results: str
    movies_card_caption: str
    movies_prep_note: str
    btn_movie_trailer: str
    btn_more_movies: str
    btn_random_movie: str
    btn_random_genre: str
    btn_movie_new_search: str
    btn_movie_exit: str
    movies_random_searching: str
    movies_genre_header: str
    movies_trailer_searching: str
    movies_trailer_not_found: str

    # Errors
    error_private_or_deleted: str
    error_unsupported_url: str
    error_file_too_large: str
    error_getfile_too_large: str
    error_geo_blocked: str
    error_rate_limit_or_auth: str
    error_duration_limit: str
    error_timeout: str
    error_track_not_found: str
    error_no_audio_in_video: str
    error_recognition_failed: str
    error_download_failed: str
    error_circle_failed: str
    error_voice_messages_forbidden: str
    error_unexpected: str
    media_disabled: str
    movies_disabled: str


RU = LocaleBundle(
    code="ru",
    label="🇷🇺 Русский",
    btn_buy_stars="⭐ Купить звёзды",
    btn_buy_premium="👑 Купить Premium",
    btn_media_hub="🎵 Видео / Shazam / Музыка",
    btn_movies="🎬 Фильмы (КП / IMDb)",
    btn_profile="👤 Мой аккаунт",
    btn_language="🌐 Язык",
    btn_rate="📊 Курс и расчёт",
    btn_orders="📦 Мои заказы",
    btn_help="ℹ️ Помощь",
    welcome_text=(
        "👋 Привет, <b>{name}</b>!\n\n"
        "Я универсальный бот 4-в-1:\n"
        "⭐ <b>Telegram Stars и Premium</b> — автодоставка через Fragment (оплата TON / USDT)\n"
        "🎬 <b>Видео из соцсетей</b> — TikTok (без водяного знака), Instagram Reels, YouTube/Shorts\n"
        "🎵 <b>Shazam, музыка и тексты</b> — распознаю трек по видео/голосу/кружочку, найду MP3 и текст песни\n"
        "🍿 <b>Поиск фильмов</b> — база Кинопоиск / IMDb с трейлерами\n\n"
        "Просто отправьте ссылку на видео, голосовое, название трека или выберите режим в меню ниже 👇"
        "{reg_hint}{id_hint}"
    ),
    help_text=(
        "<b>ℹ️ Справка по возможностям бота</b>\n\n"
        "1️⃣ <b>Stars ⭐ и Premium 👑:</b> нажмите <b>⭐ Купить звёзды</b> или <b>👑 Купить Premium</b>, укажите @username и оплатите в TON или USDT (TON) с точным Memo.\n"
        "2️⃣ <b>Видео:</b> просто пришлите ссылку на TikTok, Instagram Reels или YouTube/Shorts.\n"
        "3️⃣ <b>Shazam и MP3:</b> нажмите «🎵 Распознать музыку» под видео, пришлите голосовое/кружочек/аудио или просто напишите название песни (от 3 символов).\n"
        "4️⃣ <b>Тексты песен:</b> нажмите <b>📝 Текст песни</b> под найденным или скачанным треком.\n"
        "5️⃣ <b>Фильмы:</b> выберите <b>🎬 Фильмы (КП / IMDb)</b> и введите название.\n\n"
        "<b>Лимиты Bot API:</b> скачивание от вас до <b>{getfile_mb} МБ</b>, отправка до <b>{upload_mb} МБ</b>, аудио до <b>{max_minutes} мин</b>."
        "{support}"
    ),
    media_hub_prompt=(
        "🎵 <b>Режим видео и музыки активен!</b>\n\n"
        "• Пришлите ссылку на <b>TikTok</b>, <b>Instagram Reels</b> или <b>YouTube / Shorts</b> — скачаю MP4.\n"
        "• Отправьте <b>голосовое, кружочек, аудио или видео</b> — распознаю трек через Shazam.\n"
        "• Напишите <b>название песни или исполнителя</b> — покажу топ-5 вариантов, скачаю MP3 и текст песни."
    ),
    choose_language_title="🌐 <b>Выберите язык интерфейса / Tilni tanlang / Choose language:</b>",
    language_saved="✅ Язык обновлён: <b>{label}</b>",
    profile_registered_card=(
        "👤 <b>Ваш профиль</b>\n\n"
        "• Telegram ID: <code>{user_id}</code>\n"
        "• Имя: <b>{full_name}</b>\n"
        "• Аккаунт: <b>{account}</b>\n"
        "• Телефон: <code>{phone}</code>\n"
        "• Язык: <b>{lang_label}</b>\n"
        "• Заказов Stars/Premium: <b>{orders_count}</b>\n"
        "• Статус: <b>✅ Зарегистрирован</b>"
    ),
    profile_unregistered_prompt=(
        "👤 <b>Быстрая регистрация аккаунта</b>\n\n"
        "Чтобы привязать ваш аккаунт (и в 1 клик подставлять его при покупке Stars/Premium), просто:\n"
        "• Нажмите кнопку <b>«📱 Скинуть мой контакт»</b> ниже, <b>или</b>\n"
        "• Нажмите <b>«⚡ Привязать мой @username»</b>, <b>или</b>\n"
        "• Отправьте ваш <code>@username</code> / ссылку <code>https://t.me/...</code>"
    ),
    btn_share_contact="📱 Скинуть мой контакт / аккаунт",
    btn_confirm_my_username="⚡ Привязать мой @{username}",
    btn_update_account="✏️ Обновить аккаунт",
    btn_back_menu="◀️ Главное меню",
    registration_success=(
        "✅ <b>Аккаунт успешно привязан!</b>\n\n"
        "• Аккаунт: <b>{account}</b>\n"
        "• Телефон: <code>{phone}</code>"
    ),
    registration_invalid_account=(
        "⚠️ Не удалось распознать аккаунт. Нажмите кнопку <b>📱 Скинуть мой контакт</b> "
        "или отправьте корректный <code>@username</code> (например, <code>@durov</code>)."
    ),
    status_downloading_video="⏳ Скачиваю видео...",
    status_downloading_audio="🎧 Скачиваю и конвертирую трек в MP3...",
    status_extracting_audio="🎧 Извлекаю аудиодорожку в MP3...",
    status_recognizing="🎵 Распознаю трек через Shazam...",
    status_searching="🔎 Ищу треки...",
    status_fetching_lyrics="📝 Ищу текст песни...",
    status_making_circle="⭕ Создаю музыкальный кружок с обложкой...",
    already_processing="⏳ Дождитесь окончания предыдущей загрузки.",
    callback_expired="⚠️ Результат устарел, отправьте запрос заново.",
    circle_sent_dm="⭕ Кружок отправлен вам в личные сообщения с ботом!",
    circle_open_bot_hint="⚠️ Сначала нажмите /start в личке с ботом, чтобы получать файлы и кружки.",
    circle_choose_style=(
        "⭕ <b>Выберите стиль кружка:</b>\n\n"
        "• <b>🖼️ Просто обложка</b> — крутящаяся обложка трека\n"
        "• <b>💿 Виниловая пластинка</b> — эффект винила с бороздками и бликом"
    ),
    circle_choose_style_inline="⭕ Выберите стиль кружка кнопками под сообщением!",
    video_caption="🎬 <b>{title}</b>",
    audio_caption="🎧 <b>{artist} — {title}</b>",
    shazam_result_caption="🎵 <b>{title}</b>\n👤 <b>Исполнитель:</b> {artist}{album_line}",
    search_results_header="🔎 <b>Результаты поиска:</b> <code>{query}</code>\nВыберите трек:",
    search_no_results="😔 По вашему запросу ничего не найдено. Уточните название или исполнителя.",
    query_too_short="✏️ Введите минимум 3 символа для поиска музыки или отправьте ссылку на видео.",
    lyrics_header="📝 <b>Текст песни: {artist} — {title}</b>\n\n",
    lyrics_not_found="😔 Текст этой песни не найден в базе. Возможно, это инструментал или редкий трек.",
    similar_results_header="🔁 <b>Похожие треки для:</b> <code>{title}</code>\nВыберите трек:",
    btn_recognize_music="🎵 Распознать музыку",
    btn_download_audio_from_video="🎧 Скачать только аудио",
    btn_fallback_mp3="🎧 Скачать хотя бы MP3",
    btn_download_full_mp3="⬇️ Скачать полную версию (MP3)",
    btn_open_shazam="🔗 Открыть в Shazam",
    btn_lyrics="📝 Текст песни",
    btn_make_circle="⭕ Сделать кружок",
    btn_similar_tracks="🔁 Похожие треки",
    btn_circle_plain="🖼️ Просто обложка",
    btn_circle_vinyl="💿 Виниловая пластинка",
    btn_search_lyrics_bottom="📝 Найти текст песни",
    btn_more_tracks="➕ Больше треков",
    btn_prev_page="⬅️ Назад",
    btn_inline_search="🔍",
    btn_inline_music="🔍 Искать музыку инлайн",
    btn_inline_movies="🔍 Искать фильмы инлайн",
    inline_music_hint_title="🎵 Введите название песни или исполнителя",
    inline_music_hint_desc="Например: Miyagi, Basta или Daft Punk — найду трек, текст и кружок",
    inline_movie_hint_title="🎬 Поиск фильмов: напишите «фильм название»",
    inline_movie_hint_desc="Например: фильм Интерстеллар — постер, рейтинг и трейлер",
    inline_btn_download_mp3="🎧 Скачать MP3",
    inline_btn_movie_details="🎬 Подробнее",
    inline_movies_switch_btn="🎬 Поиск фильмов в боте",
    inline_music_switch_btn="🎵 Поиск музыки в боте",
    inline_sent_to_dm="✅ Отправлено вам в личные сообщения с ботом!",
    movies_prompt=(
        "🎬 <b>Поиск фильмов и сериалов (Кинопоиск / IMDb)</b>\n\n"
        "Введите название фильма или сериала (например: <code>Интерстеллар</code> или <code>Inception</code>).\n"
        "<i>Также можно искать в любом чате через инлайн-кнопку ниже.</i>"
    ),
    movies_searching="🎬 Ищу фильмы...",
    movies_results_header="🍿 <b>Найденные фильмы по запросу:</b> <code>{query}</code>\nВыберите карточку:",
    movies_no_results="😔 Фильмы по запросу <code>{query}</code> не найдены. Попробуйте другое название.",
    movies_card_caption=(
        "🎬 <b>{title}</b>{orig_line}\n"
        "{year_line}{rating_line}{genres_line}{cast_line}{desc_line}"
        "{prep_line}"
    ),
    movies_prep_note="\n\n<i>🧩 Модуль кинопоиска готов к расширению (подключите KINOPOISK_API_KEY / TMDB_API_KEY в .env для полных описаний и рейтингов РФ).</i>",
    btn_movie_trailer="🎥 Смотреть / найти трейлер",
    btn_more_movies="➕ Больше фильмов",
    btn_random_movie="🎲 Случайный фильм",
    btn_random_genre="🎭 Случайный жанр",
    btn_movie_new_search="🔎 Искать другой фильм",
    btn_movie_exit="◀️ Выйти из фильмов",
    movies_random_searching="🎲 Подбираю случайный фильм...",
    movies_genre_header="🎭 <b>Жанр: {genre}</b> — подборка фильмов:\nВыберите карточку:",
    movies_trailer_searching="🎥 Ищу трейлер на YouTube...",
    movies_trailer_not_found="😔 Трейлер не найден или превышает лимит Telegram.",
    error_private_or_deleted="🔒 Не удалось получить доступ: аккаунт приватный, видео удалено или закрыто.",
    error_unsupported_url="❌ Эта ссылка не поддерживается. Поддерживаются TikTok, Instagram Reels и YouTube / Shorts.",
    error_file_too_large="📦 Файл превышает лимит Telegram ({upload_mb} МБ), и более лёгкий формат не найден.",
    error_getfile_too_large="📦 Файл превышает лимит Telegram Bot API на скачивание ({getfile_mb} МБ). Отправьте фрагмент поменьше.",
    error_geo_blocked="🌍 Контент недоступен из-за гео-блокировки площадки.",
    error_rate_limit_or_auth="🛡 Площадка временно ограничила доступ или требует cookies. Попробуйте чуть позже.",
    error_duration_limit="⏱ Трек длиннее лимита ({max_minutes} мин). Выберите более короткую версию.",
    error_timeout="⌛ Время ожидания истекло. Попробуйте повторить позже.",
    error_track_not_found="😔 Трек не найден. Попробуйте фрагмент длиннее и без посторонних шумов.",
    error_no_audio_in_video="🔇 В этом видео нет звуковой дорожки.",
    error_recognition_failed="⚠️ Ошибка обращения к Shazam. Попробуйте ещё раз позже.",
    error_download_failed="⚠️ Не удалось скачать медиа. Проверьте ссылку и попробуйте снова.",
    error_circle_failed="⚠️ Не удалось создать музыкальный кружок. Попробуйте позже.",
    error_voice_messages_forbidden=(
        "🔒 Не могу отправить кружок: в ваших настройках приватности Telegram запрещены голосовые и видеосообщения."
    ),
    error_unexpected="⚠️ Произошла непредвиденная ошибка. Попробуйте позже.",
    media_disabled="🔴 Модуль видео и музыки временно на техобслуживании. Попробуйте позже.",
    movies_disabled="🔴 Поиск фильмов временно на техобслуживании. Попробуйте позже.",
)

UZ = LocaleBundle(
    code="uz",
    label="🇺🇿 O'zbekcha",
    btn_buy_stars="⭐ Stars sotib olish",
    btn_buy_premium="👑 Premium sotib olish",
    btn_media_hub="🎵 Video / Shazam / Musiqa",
    btn_movies="🎬 Filmlar (KP / IMDb)",
    btn_profile="👤 Mening akkauntim",
    btn_language="🌐 Til / Язык",
    btn_rate="📊 Kurs va narx",
    btn_orders="📦 Buyurtmalarim",
    btn_help="ℹ️ Yordam",
    welcome_text=(
        "👋 Salom, <b>{name}</b>!\n\n"
        "Men 4-in-1 universal botman:\n"
        "⭐ <b>Telegram Stars va Premium</b> — Fragment orqali avtomatik yetkazib berish (TON / USDT)\n"
        "🎬 <b>Ijtimoiy tarmoqlardan video</b> — TikTok (belgisiz), Instagram Reels, YouTube/Shorts\n"
        "🎵 <b>Shazam, musiqa va matnlar</b> — ovoz/video/doiradan qo'shiqni topaman, MP3 va matnini beraman\n"
        "🍿 <b>Filmlar qidiruvi</b> — Kinopoisk / IMDb bazasi va treylerlar\n\n"
        "Video havola, ovozli xabar, qo'shiq nomini yuboring yoki pastdagi menyuni tanlang 👇"
        "{reg_hint}{id_hint}"
    ),
    help_text=(
        "<b>ℹ️ Bot imkoniyatlari haqida</b>\n\n"
        "1️⃣ <b>Stars ⭐ va Premium 👑:</b> menyudan tanlang, @username kiriting va TON/USDT orqali to'lang.\n"
        "2️⃣ <b>Video:</b> TikTok, Instagram Reels yoki YouTube/Shorts havolasini yuboring.\n"
        "3️⃣ <b>Shazam va MP3:</b> video ostidagi «🎵 Musiqani aniqlash» tugmasini bosing, ovozli xabar yuboring yoki qo'shiq nomini yozing.\n"
        "4️⃣ <b>Qo'shiq matni:</b> tanlangan qo'shiq ostidagi <b>📝 Qo'shiq matni</b> tugmasini bosing.\n"
        "5️⃣ <b>Filmlar:</b> <b>🎬 Filmlar (KP / IMDb)</b> bo'limiga o'ting.\n\n"
        "<b>Bot API limitlari:</b> yuklash <b>{getfile_mb} MB</b> gacha, yuborish <b>{upload_mb} MB</b> gacha, audio <b>{max_minutes} daq</b> gacha."
        "{support}"
    ),
    media_hub_prompt=(
        "🎵 <b>Video va musiqa rejimi faol!</b>\n\n"
        "• <b>TikTok</b>, <b>Instagram Reels</b> yoki <b>YouTube / Shorts</b> havolasini yuboring.\n"
        "• <b>Ovozli xabar, dumaloq video, audio yoki video</b> yuboring — Shazam orqali topaman.\n"
        "• <b>Qo'shiq nomini</b> yozing — top-5 natija, MP3 va qo'shiq matnini beraman."
    ),
    choose_language_title="🌐 <b>Tilni tanlang / Выберите язык / Choose language:</b>",
    language_saved="✅ Til o'zgartirildi: <b>{label}</b>",
    profile_registered_card=(
        "👤 <b>Sizning profilingiz</b>\n\n"
        "• Telegram ID: <code>{user_id}</code>\n"
        "• Ism: <b>{full_name}</b>\n"
        "• Akkaunt: <b>{account}</b>\n"
        "• Telefon: <code>{phone}</code>\n"
        "• Til: <b>{lang_label}</b>\n"
        "• Stars/Premium buyurtmalari: <b>{orders_count}</b>\n"
        "• Holat: <b>✅ Ro'yxatdan o'tgan</b>"
    ),
    profile_unregistered_prompt=(
        "👤 <b>Tezkor ro'yxatdan o'tish</b>\n\n"
        "Akkauntingizni bog'lash uchun quyidagilardan birini bajaring:\n"
        "• Pastdagi <b>«📱 Kontakti yuborish»</b> tugmasini bosing, <b>yoki</b>\n"
        "• <b>«⚡ Mening @username»</b> tugmasini bosing, <b>yoki</b>\n"
        "• <code>@username</code> / <code>https://t.me/...</code> yuboring"
    ),
    btn_share_contact="📱 Kontakt / akkauntni yuborish",
    btn_confirm_my_username="⚡ @{username} ni ulash",
    btn_update_account="✏️ Akkauntni yangilash",
    btn_back_menu="◀️ Bosh menyu",
    registration_success=(
        "✅ <b>Akkaunt muvaffaqiyatli ulandi!</b>\n\n"
        "• Akkaunt: <b>{account}</b>\n"
        "• Telefon: <code>{phone}</code>"
    ),
    registration_invalid_account=(
        "⚠️ Akkauntni aniqlab bo'lmadi. <b>📱 Kontakti yuborish</b> tugmasini bosing "
        "yoki to'g'ri <code>@username</code> yuboring (masalan, <code>@durov</code>)."
    ),
    status_downloading_video="⏳ Video yuklanmoqda...",
    status_downloading_audio="🎧 Qo'shiq MP3 formatda yuklanmoqda...",
    status_extracting_audio="🎧 Videodan audio ajratilmoqda...",
    status_recognizing="🎵 Shazam orqali qo'shiq qidirilmoqda...",
    status_searching="🔎 Qo'shiqlar qidirilmoqda...",
    status_fetching_lyrics="📝 Qo'shiq matni qidirilmoqda...",
    status_making_circle="⭕ Muqovali doira video tayyorlanmoqda...",
    already_processing="⏳ Avvalgi yuklash tugashini kuting.",
    callback_expired="⚠️ Natija eskirgan, so'rovni qayta yuboring.",
    circle_sent_dm="⭕ Doira video bot bilan shaxsiy chatga yuborildi!",
    circle_open_bot_hint="⚠️ Fayllarni olish uchun avval botda /start bosing.",
    circle_choose_style=(
        "⭕ <b>Doira video uslubini tanlang:</b>\n\n"
        "• <b>🖼️ Oddiy muqova</b> — aylanuvchi trek muqovasi\n"
        "• <b>💿 Vinil plastinka</b> — vinil chiziqlari va yaltiroq effekt"
    ),
    circle_choose_style_inline="⭕ Pastdagi tugmalardan doira video uslubini tanlang!",
    video_caption="🎬 <b>{title}</b>",
    audio_caption="🎧 <b>{artist} — {title}</b>",
    shazam_result_caption="🎵 <b>{title}</b>\n👤 <b>Ijrochi:</b> {artist}{album_line}",
    search_results_header="🔎 <b>Qidiruv natijalari:</b> <code>{query}</code>\nQo'shiqni tanlang:",
    search_no_results="😔 So'rovingiz bo'yicha hech narsa topilmadi.",
    query_too_short="✏️ Qidirish uchun kamida 3 ta belgi kiriting yoki video havola yuboring.",
    lyrics_header="📝 <b>Qo'shiq matni: {artist} — {title}</b>\n\n",
    lyrics_not_found="😔 Bu qo'shiq matni bazadan topilmadi.",
    similar_results_header="🔁 <b>O'xshash qo'shiqlar:</b> <code>{title}</code>\nTanlang:",
    btn_recognize_music="🎵 Musiqani aniqlash",
    btn_download_audio_from_video="🎧 Faqat audio yuklash",
    btn_fallback_mp3="🎧 MP3 shaklida yuklash",
    btn_download_full_mp3="⬇️ To'liq versiyani yuklash (MP3)",
    btn_open_shazam="🔗 Shazam'da ochish",
    btn_lyrics="📝 Qo'shiq matni",
    btn_make_circle="⭕ Doira video",
    btn_similar_tracks="🔁 O'xshash treklar",
    btn_circle_plain="🖼️ Oddiy muqova",
    btn_circle_vinyl="💿 Vinil plastinka",
    btn_search_lyrics_bottom="📝 Qo'shiq matnini topish",
    btn_more_tracks="➕ Ko'proq treklar",
    btn_prev_page="⬅️ Orqaga",
    btn_inline_search="🔍",
    btn_inline_music="🔍 Inline musiqa qidirish",
    btn_inline_movies="🔍 Inline film qidirish",
    inline_music_hint_title="🎵 Qo'shiq yoki ijrochi nomini kiriting",
    inline_music_hint_desc="Masalan: Miyagi yoki Daft Punk — trek, matn va doira video",
    inline_movie_hint_title="🎬 Film qidiruvi: «фильм nomi» deb yozing",
    inline_movie_hint_desc="Masalan: фильм Interstellar — poster, reyting va treyler",
    inline_btn_download_mp3="🎧 MP3 yuklash",
    inline_btn_movie_details="🎬 Batafsil",
    inline_movies_switch_btn="🎬 Botda filmlarni qidirish",
    inline_music_switch_btn="🎵 Botda musiqani qidirish",
    inline_sent_to_dm="✅ Bot bilan shaxsiy chatga yuborildi!",
    movies_prompt=(
        "🎬 <b>Filmlar va seriallar qidiruvi (Kinopoisk / IMDb)</b>\n\n"
        "Film yoki serial nomini kiriting (masalan: <code>Inception</code> yoki <code>Interstellar</code>).\n"
        "<i>Shuningdek, pastdagi tugma orqali inline qidirishingiz mumkin.</i>"
    ),
    movies_searching="🎬 Filmlar qidirilmoqda...",
    movies_results_header="🍿 <b>Topilgan filmlar:</b> <code>{query}</code>\nTanlang:",
    movies_no_results="😔 <code>{query}</code> bo'yicha film topilmadi.",
    movies_card_caption=(
        "🎬 <b>{title}</b>{orig_line}\n"
        "{year_line}{rating_line}{genres_line}{cast_line}{desc_line}"
        "{prep_line}"
    ),
    movies_prep_note="\n\n<i>🧩 To'liq tavsiflar va KP/TMDB reytinglari uchun .env ga KINOPOISK_API_KEY / TMDB_API_KEY qo'shing.</i>",
    btn_movie_trailer="🎥 Treylerni topish",
    btn_more_movies="➕ Ko'proq filmlar",
    btn_random_movie="🎲 Tasodifiy film",
    btn_random_genre="🎭 Tasodifiy janr",
    btn_movie_new_search="🔎 Boshqa film qidirish",
    btn_movie_exit="◀️ Filmlardan chiqish",
    movies_random_searching="🎲 Tasodifiy film tanlanmoqda...",
    movies_genre_header="🎭 <b>Janr: {genre}</b> — filmlar to'plami:\nTanlang:",
    movies_trailer_searching="🎥 YouTube'dan treyler qidirilmoqda...",
    movies_trailer_not_found="😔 Treyler topilmadi yoki Telegram limitidan katta.",
    error_private_or_deleted="🔒 Kontent yopiq, o'chirilgan yoki shaxsiy akkauntda.",
    error_unsupported_url="❌ Bu havola qo'llab-quvvatlanmaydi. TikTok, Instagram Reels va YouTube/Shorts ishlaydi.",
    error_file_too_large="📦 Fayl Telegram limitidan ({upload_mb} MB) katta.",
    error_getfile_too_large="📦 Fayl Bot API yuklash limitidan ({getfile_mb} MB) katta.",
    error_geo_blocked="🌍 Kontent hududingizda bloklangan.",
    error_rate_limit_or_auth="🛡 Platforma vaqtincha cheklov qo'ydi yoki cookies talab qilmoqda.",
    error_duration_limit="⏱ Audio uzunligi limitdan ({max_minutes} daq) oshib ketdi.",
    error_timeout="⌛ Kutish vaqti tugadi. Qayta urinib ko'ring.",
    error_track_not_found="😔 Qo'shiq topilmadi. Aniqroq parcha yuboring.",
    error_no_audio_in_video="🔇 Bu videoda ovoz yo'q.",
    error_recognition_failed="⚠️ Shazam bilan bog'lanishda xatolik.",
    error_download_failed="⚠️ Yuklab bo'lmadi. Havolani tekshiring.",
    error_circle_failed="⚠️ Doira video yaratib bo'lmadi. Keyinroq urinib ko'ring.",
    error_voice_messages_forbidden=(
        "🔒 Doira video yuborib bo'lmadi: Telegram maxfiylik sozlamalarida ovozli va video xabarlar taqiqlangan."
    ),
    error_unexpected="⚠️ Kutilmagan xatolik yuz berdi. Keyinroq urinib ko'ring.",
    media_disabled="🔴 Video va musiqa bo'limi vaqtincha texnik xizmatda.",
    movies_disabled="🔴 Filmlar qidiruvi vaqtincha texnik xizmatda.",
)

EN = LocaleBundle(
    code="en",
    label="🇬🇧 English",
    btn_buy_stars="⭐ Buy Stars",
    btn_buy_premium="👑 Buy Premium",
    btn_media_hub="🎵 Video / Shazam / Music",
    btn_movies="🎬 Movies (KP / IMDb)",
    btn_profile="👤 My Account",
    btn_language="🌐 Language",
    btn_rate="📊 Rates",
    btn_orders="📦 My Orders",
    btn_help="ℹ️ Help",
    welcome_text=(
        "👋 Hi, <b>{name}</b>!\n\n"
        "I am an all-in-one 4-in-1 bot:\n"
        "⭐ <b>Telegram Stars & Premium</b> — instant Fragment delivery (TON / USDT)\n"
        "🎬 <b>Social Media Downloader</b> — TikTok (no watermark), Instagram Reels, YouTube/Shorts\n"
        "🎵 <b>Shazam, Music & Lyrics</b> — identify songs from video/voice/video notes, download MP3 & lyrics\n"
        "🍿 <b>Movie Search</b> — Kinopoisk / IMDb database & trailers\n\n"
        "Send a video link, voice note, song name, or pick an option below 👇"
        "{reg_hint}{id_hint}"
    ),
    help_text=(
        "<b>ℹ️ Bot Guide</b>\n\n"
        "1️⃣ <b>Stars ⭐ & Premium 👑:</b> tap <b>⭐ Buy Stars</b> or <b>👑 Buy Premium</b>, enter @username, pay TON/USDT with exact Memo.\n"
        "2️⃣ <b>Videos:</b> paste a TikTok, Instagram Reels, or YouTube/Shorts link.\n"
        "3️⃣ <b>Shazam & MP3:</b> tap «🎵 Recognize Music» below a video, send voice/audio/video, or type a song title.\n"
        "4️⃣ <b>Lyrics:</b> tap <b>📝 Lyrics</b> under any recognized or downloaded track.\n"
        "5️⃣ <b>Movies:</b> choose <b>🎬 Movies (KP / IMDb)</b> and type a movie title.\n\n"
        "<b>Bot API limits:</b> incoming files up to <b>{getfile_mb} MB</b>, uploads up to <b>{upload_mb} MB</b>, audio up to <b>{max_minutes} min</b>."
        "{support}"
    ),
    media_hub_prompt=(
        "🎵 <b>Video & Music mode active!</b>\n\n"
        "• Paste a <b>TikTok</b>, <b>Instagram Reels</b>, or <b>YouTube / Shorts</b> link for MP4.\n"
        "• Send a <b>voice note, video note, audio, or video</b> for Shazam.\n"
        "• Type a <b>song or artist name</b> for top-5 tracks, MP3 download, and lyrics."
    ),
    choose_language_title="🌐 <b>Choose language / Выберите язык / Tilni tanlang:</b>",
    language_saved="✅ Language updated: <b>{label}</b>",
    profile_registered_card=(
        "👤 <b>Your Profile</b>\n\n"
        "• Telegram ID: <code>{user_id}</code>\n"
        "• Name: <b>{full_name}</b>\n"
        "• Account: <b>{account}</b>\n"
        "• Phone: <code>{phone}</code>\n"
        "• Language: <b>{lang_label}</b>\n"
        "• Stars/Premium Orders: <b>{orders_count}</b>\n"
        "• Status: <b>✅ Registered</b>"
    ),
    profile_unregistered_prompt=(
        "👤 <b>Quick Account Registration</b>\n\n"
        "Link your account in seconds (and auto-fill it for Stars/Premium):\n"
        "• Tap <b>«📱 Share my contact»</b> below, <b>or</b>\n"
        "• Tap <b>«⚡ Link my @username»</b>, <b>or</b>\n"
        "• Send your <code>@username</code> / <code>https://t.me/...</code>"
    ),
    btn_share_contact="📱 Share my contact / account",
    btn_confirm_my_username="⚡ Link my @{username}",
    btn_update_account="✏️ Update account",
    btn_back_menu="◀️ Main Menu",
    registration_success=(
        "✅ <b>Account linked successfully!</b>\n\n"
        "• Account: <b>{account}</b>\n"
        "• Phone: <code>{phone}</code>"
    ),
    registration_invalid_account=(
        "⚠️ Could not recognize the account. Tap <b>📱 Share my contact</b> "
        "or send a valid <code>@username</code> (e.g. <code>@durov</code>)."
    ),
    status_downloading_video="⏳ Downloading video...",
    status_downloading_audio="🎧 Downloading and converting to MP3...",
    status_extracting_audio="🎧 Extracting audio to MP3...",
    status_recognizing="🎵 Identifying track via Shazam...",
    status_searching="🔎 Searching tracks...",
    status_fetching_lyrics="📝 Fetching lyrics...",
    status_making_circle="⭕ Creating music video note with cover...",
    already_processing="⏳ Please wait until the previous download finishes.",
    callback_expired="⚠️ Result expired, please send your request again.",
    circle_sent_dm="⭕ Video note sent to your direct chat with the bot!",
    circle_open_bot_hint="⚠️ Start the bot in DM (/start) first to receive audio or video notes.",
    circle_choose_style=(
        "⭕ <b>Choose video note style:</b>\n\n"
        "• <b>🖼️ Spinning cover</b> — rotating album artwork\n"
        "• <b>💿 Vinyl record</b> — picture-disc vinyl grooves &amp; gloss"
    ),
    circle_choose_style_inline="⭕ Choose the video note style using the buttons below!",
    video_caption="🎬 <b>{title}</b>",
    audio_caption="🎧 <b>{artist} — {title}</b>",
    shazam_result_caption="🎵 <b>{title}</b>\n👤 <b>Artist:</b> {artist}{album_line}",
    search_results_header="🔎 <b>Search results for:</b> <code>{query}</code>\nChoose a track:",
    search_no_results="😔 Nothing found. Try refining the song title or artist.",
    query_too_short="✏️ Enter at least 3 characters to search music or paste a video link.",
    lyrics_header="📝 <b>Lyrics: {artist} — {title}</b>\n\n",
    lyrics_not_found="😔 Lyrics not found for this track.",
    similar_results_header="🔁 <b>Similar tracks for:</b> <code>{title}</code>\nSelect a track:",
    btn_recognize_music="🎵 Recognize Music",
    btn_download_audio_from_video="🎧 Audio Only (MP3)",
    btn_fallback_mp3="🎧 Download MP3 Instead",
    btn_download_full_mp3="⬇️ Download Full MP3",
    btn_open_shazam="🔗 Open in Shazam",
    btn_lyrics="📝 Lyrics",
    btn_make_circle="⭕ Video Note",
    btn_similar_tracks="🔁 Similar Tracks",
    btn_circle_plain="🖼️ Spinning cover",
    btn_circle_vinyl="💿 Vinyl record",
    btn_search_lyrics_bottom="📝 Find Lyrics",
    btn_more_tracks="➕ More Tracks",
    btn_prev_page="⬅️ Back",
    btn_inline_search="🔍",
    btn_inline_music="🔍 Search Music Inline",
    btn_inline_movies="🔍 Search Movies Inline",
    inline_music_hint_title="🎵 Type a song or artist name",
    inline_music_hint_desc="E.g. Daft Punk or Miyagi — get MP3, lyrics, and video note",
    inline_movie_hint_title="🎬 Movie search: type «movie title»",
    inline_movie_hint_desc="E.g. movie Interstellar — poster, rating, and trailer",
    inline_btn_download_mp3="🎧 Download MP3",
    inline_btn_movie_details="🎬 Details",
    inline_movies_switch_btn="🎬 Search Movies in Bot",
    inline_music_switch_btn="🎵 Search Music in Bot",
    inline_sent_to_dm="✅ Sent to your direct chat with the bot!",
    movies_prompt=(
        "🎬 <b>Movie & TV Search (Kinopoisk / IMDb)</b>\n\n"
        "Enter a movie or series title (e.g., <code>Inception</code> or <code>Interstellar</code>).\n"
        "<i>You can also search inline in any chat using the button below.</i>"
    ),
    movies_searching="🎬 Searching movies...",
    movies_results_header="🍿 <b>Movies matching:</b> <code>{query}</code>\nSelect a title:",
    movies_no_results="😔 No movies found for <code>{query}</code>.",
    movies_card_caption=(
        "🎬 <b>{title}</b>{orig_line}\n"
        "{year_line}{rating_line}{genres_line}{cast_line}{desc_line}"
        "{prep_line}"
    ),
    movies_prep_note="\n\n<i>🧩 Ready for full KP/TMDB integration (add KINOPOISK_API_KEY / TMDB_API_KEY in .env).</i>",
    btn_movie_trailer="🎥 Watch / Find Trailer",
    btn_more_movies="➕ More Movies",
    btn_random_movie="🎲 Random Movie",
    btn_random_genre="🎭 Random Genre",
    btn_movie_new_search="🔎 Search Another Movie",
    btn_movie_exit="◀️ Exit Movies",
    movies_random_searching="🎲 Picking a random movie...",
    movies_genre_header="🎭 <b>Genre: {genre}</b> — curated picks:\nSelect a title:",
    movies_trailer_searching="🎥 Searching YouTube trailer...",
    movies_trailer_not_found="😔 Trailer not found or exceeds Telegram file size limit.",
    error_private_or_deleted="🔒 Content is private, deleted, or unavailable.",
    error_unsupported_url="❌ Unsupported link. TikTok, Instagram Reels, and YouTube / Shorts are supported.",
    error_file_too_large="📦 File exceeds Telegram limit ({upload_mb} MB) and no smaller format is available.",
    error_getfile_too_large="📦 File exceeds Telegram Bot API getFile limit ({getfile_mb} MB). Send a shorter clip.",
    error_geo_blocked="🌍 Content is geo-restricted in this region.",
    error_rate_limit_or_auth="🛡 Platform rate-limited this request or requires cookies. Try again later.",
    error_duration_limit="⏱ Track exceeds duration limit ({max_minutes} min).",
    error_timeout="⌛ Operation timed out. Please try again later.",
    error_track_not_found="😔 Track not recognized. Try a clearer or longer audio snippet.",
    error_no_audio_in_video="🔇 This video has no audio track.",
    error_recognition_failed="⚠️ Shazam service error. Please try again later.",
    error_download_failed="⚠️ Download failed. Check the link and try again.",
    error_circle_failed="⚠️ Could not create music video note. Please try again later.",
    error_voice_messages_forbidden=(
        "🔒 Cannot send video note: voice and video messages are restricted in your Telegram privacy settings."
    ),
    error_unexpected="⚠️ An unexpected error occurred. Please try again later.",
    media_disabled="🔴 Video & Music module is temporarily under maintenance.",
    movies_disabled="🔴 Movie Search module is temporarily under maintenance.",
)

LOCALES: dict[str, LocaleBundle] = {
    "ru": RU,
    "uz": UZ,
    "en": EN,
}


def get_locale(lang: str = "ru") -> LocaleBundle:
    """Return localization bundle by language code, defaulting to Russian."""
    return LOCALES.get((lang or "ru").lower(), RU)


def all_menu_button_texts() -> frozenset[str]:
    """Collect every localized ReplyKeyboard button text so FSM/search handlers never collide."""
    texts: set[str] = {BTN_ADMIN}
    for loc in LOCALES.values():
        texts.update(
            {
                loc.btn_buy_stars,
                loc.btn_buy_premium,
                loc.btn_media_hub,
                loc.btn_movies,
                loc.btn_profile,
                loc.btn_language,
                loc.btn_rate,
                loc.btn_orders,
                loc.btn_help,
                loc.btn_share_contact,
                loc.btn_back_menu,
                loc.btn_movie_exit,
            }
        )
    return frozenset(texts)


ALL_MENU_BUTTON_TEXTS: frozenset[str] = all_menu_button_texts()

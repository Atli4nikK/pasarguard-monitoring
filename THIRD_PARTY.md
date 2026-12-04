# Географические данные

`static/regions.geojson` — выборка регионов России из Natural Earth,
масштаб 1:50m, слой `admin_1_states_provinces`. Оставлены геометрия,
`iso_3166_2` (как `code`) и `name_ru` (как `name`).

Источник: https://github.com/nvkelso/natural-earth-vector/blob/master/geojson/ne_50m_admin_1_states_provinces.geojson

Получено 2026-12-04. Natural Earth предоставляет данные в общественное достояние:
https://www.naturalearthdata.com/about/terms-of-use/

Исправлена перестановка ISO-кодов у Москвы и Московской области в исходном слое:
Москва — RU-MOW, область — RU-MOS. Геометрия и русские названия сохранены.
Сверка: https://www.iso.org/files/live/sites/isoorg/files/archive/pdf/en/newsletter_i-9.pdf

Это обзорная картографическая подложка. GeoIP-база в модуль не включена и
устанавливается владельцем по лицензии её поставщика. Карта, таблица и GeoIP
могут использовать разные наборы регионов; таблица сохраняет все полученные коды.

## Необязательная DB-IP Lite City

Поддерживается локальная MMDB DB-IP Lite City (CC BY 4.0):
https://db-ip.com/db/download/ip-to-city-lite

При её использовании экран показывает обязательную ссылку «IP Geolocation by DB-IP».
База не включена в репозиторий и не публикуется вместе с модулем.

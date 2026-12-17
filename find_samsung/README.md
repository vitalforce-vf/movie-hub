# Find\_samsung\_tizen

Поиск UPnP-эндпоинтов телевизора Samsung в локальной сети и определение
`controlURL` для команд AVTransport (Play / Pause / Seek / Stop) и
RenderingControl (громкость).

Утилита ничего не меняет на телевизоре — только читает. Безопасно.
Работает на любом Python 3, сторонних библиотек не требует.

## Зачем

Для управления телевизором по UPnP нужно знать точный `controlURL`:

* старый Samsung (не Tizen) слушает порт **7676**, пути вида `/smp\_26\_`;
* Tizen (в т.ч. мониторы) слушает порт **9197**, путь
`/upnp/control/AVTransport1`.

SSDP у Tizen часто молчит (мультикаст режется роутером, фаерволом, другой
подсетью), поэтому одного `M-SEARCH` мало. Утилита идёт тремя слоями:
SSDP → прямое чтение XML-описания → HTTP-перебор путей → SOAP-проба.

## Запуск

&#x20;   python find\_samsung\_tizen.py ВАШ IP ТЕЛЕВИЗОРА


Без аргумента напечатает подсказку и выйдет.

## Что делает (по шагам)

1. **SSDP M-SEARCH** — мультикаст `239.255.255.250:1900` + unicast на
`1900`, `7676`, `9197`. Из ответов собираются `LOCATION` URL.
Если SSDP не ответил — это не ошибка, идём дальше.
2. **Чтение описания** — по каждому `LOCATION` скачивается XML устройства
(`urllib`). Внутри `<service>`-блоков ищется `serviceType` с
`AVTransport` / `RenderingControl` и их `controlURL`.
Относительный `controlURL` (например `/upnp/control/AVTransport1`)
достраивается до абсолютного **с портом из того же LOCATION** — так
для Tizen не потеряется `9197`, а для старого монитора останется `7676`.
3. **Перебор путей** — на портах `7676` и `9197` пробуются известные пути
(Tizen: `/upnp/control/AVTransport1`, `/upnp/control/RenderingControl1`,
`/upnp/AVTransport/1`, `/upnp/RenderingControl/1`; старый Samsung:
`/smp\_26\_`, `/smp\_1`…`/smp\_15`; общие: `/rootDesc.xml`,
`/description.xml`, `/upnp.xml` и т.д.).
`400` на `9197` — **не** признак неверного пути: Tizen не принимает
`GET` на controlURL, нужен `POST`. Поэтому шаг 3 только находит живой
порт и путь, а подтверждает их шаг 4.
4. **SOAP-проба** — `POST` на `http://ip:9197/upnp/control/AVTransport1`
с телом `GetTransportInfo` (заголовки `Content-Type: text/xml; charset="utf-8"` и `SOAPAction`). Ответ `200` + `CurrentTransportState`
в теле означает: endpoint рабочий, им можно управлять. Если AVTransport
не ответил — тем же методом пробуется `RenderingControl1`.

## Как понять результат

Ищите в выводе одну из строк:

&#x20;   ✅ AVTransport control URL: http:// ВАШ IP ТЕЛЕВИЗОРА:7676/smp\_26\_

&#x20;   ✅ RenderingControl control URL: http:// ВАШ IP ТЕЛЕВИЗОРА:7676/smp\_20\_

&#x20;   ✅ AVTransport control URL: http:// ВАШ IP ТЕЛЕВИЗОРА:9197/upnp/control/AVTransport1
    ✅ AVTransport control URL (рабочий): http:// ВАШ IP ТЕЛЕВИЗОРА:9197/upnp/control/AVTransport1


Первая — из XML-описания (шаг 2). Вторая — подтверждена SOAP-запросом (шаг 4),
именно она идёт в `myvideo.py`.

Если ни одной строки нет, но `9197` отвечает `400` на GET — порт жив, путь
вероятен; SOAP-проба скажет точно. 

## Порты и пути (кратко)

|Устройство|Порт|controlURL|Метод|
|-|-|-|-|
|Старый Samsung|7676|`/smp\_26\_` и подобные|GET (описание)|
|Tizen|9197|`/upnp/control/AVTransport1`|POST (SOAP)|

## Ограничения

* Windows: `WinError 10061` (connection refused) на `7676` — норма, это
порт старого монитора, Tizen его не слушает.
* `400` на `GET /upnp/control/AVTransport1` — норма, не ошибка пути.
* SSDP может молчать из-за мультикаст-фильтрации — не влияет на шаги 3–4.

## Пример полного прогона

&#x20;   === Поиск UPnP на Samsung TV ВАШ IP ТЕЛЕВИЗОРА ===

    \[1/4] SSDP M-SEARCH...
    \[2/4] SSDP не ответил. Пробуем прямые пути...
    \[3/4] Перебор известных путей на 7676 и 9197...
       9197/upnp/control/AVTransport1 → 400
       …
    \[4/4] SOAP-проба на 9197 (Tizen AVTransport)...
    === SOAP-проба: POST http://ВАШ IP ТЕЛЕВИЗОРА:9197/upnp/control/AVTransport1 ===
    HTTP 200, 512 байт
    ✅ SOAP-ответ получен. CurrentTransportState: STOPPED
    ✅ AVTransport control URL (рабочий): http://ВАШ IP ТЕЛЕВИЗОРА:9197/upnp/control/AVTransport1

    === Готово ===


# Kontrakt: co Piwnica czyta z innych usług

Po co: zmiana po drugiej stronie (ariku.pl, Luneta, Vikunja, Forgejo, dostawcy AI) nie ma psuć pulpitu po cichu.
Zmieniasz trasę albo pole z tego pliku, to najpierw sprawdź, co tu o nim napisane.

Piwnica tylko czyta: zapytania HTTP z listy to `GET` i nic nie jest po drugiej stronie zmieniane. Wyjątki
to łącze pamięci Wise One (`POST`, domyślnie wyłączone) i akcje, o które właściciel poprosił Wise One: nowe albo
zamknięte zadanie w Vikunji, przełączenie światła w Home Assistancie, ponowienie builda w Forgejo (sekcje niżej).
Drobne z `[wise_one] auto_actions` dzieją się od razu z „Cofnij”, reszta dopiero po kliknięciu „Tak”;
`auto_actions = []` znaczy, że każda czeka na kliknięcie.
W jednym miejscu pytają Piwnicę inni: telefon właściciela, sekcja „Telefon: rozmowa z Wise One”.
Pola spoza tabel są ignorowane, więc dodanie nowego niczego nie psuje. Przykłady w tym pliku mają wymyślone
dane i są uruchamiane w `tests/test_contract.py` przez te same funkcje, które czytają prawdziwe odpowiedzi.
Test pilnuje też, że lista ścieżek `/api/` w tabeli niżej zgadza się z kodem.

## Lista ścieżek

| Trasa | Usługa | Dostęp | Limit czasu | Jak często |
|---|---|---|---|---|
| `GET /api/infra/inventory` | ariku.pl | token urządzenia Lunety: plik `[afterlife] token_file` (`luneta.token`), tylko właściciel | 10 s | `[updates] interval`, 300 s |
| `GET /api/infra/system-updater/status` | ariku.pl | osobny token tylko do odczytu `SYSTEM_UPDATER_STATUS_TOKEN`: plik `[updates] status_token_file` | 10 s | `[updates] interval`, 300 s; 15 s, gdy aktualizacja trwa |
| `GET /api/companion/now` | ariku.pl | token urządzenia Lunety | 5 s | 60 s |
| `GET /api/luneta/state?game={game}` | ariku.pl (kontrakt agenta Lunety) | token urządzenia Lunety | 5 s | 300 s, po jednym zapytaniu na grę |
| `GET /api/luneta/wise-one/memory` | ariku.pl (propozycja, #1546) | token urządzenia Lunety głównego właściciela: plik `[wise_one] link_token_file`; inne konto dostaje 403 | `[wise_one] link_timeout`, 4 s | przed odpowiedzią w rozmowie, najwyżej raz na 30 s |
| `POST /api/luneta/wise-one/memory` | ariku.pl (propozycja, #1546) | jak wyżej | jak wyżej | po odpowiedzi w rozmowie, gdy jest co wysłać |
| `POST /v1/audio/speech`, `GET /health` | serwer mowy na tym komputerze (`[wise_one] voice_url`, http albo gniazdo `unix:`) | brak | 60 s, `/health` 2 s | gdy Wise One czyta odpowiedź na głos (`voice = true`), raz na zdanie |
| `GET /api/v1/tasks` | Vikunja | plik `[wise_one] token_file`, inaczej zmienna `VIKUNJA_API_TOKEN` | 10 s | Wise One 300 s, kowadło `[anvil] interval` 60 s; po błędach coraz rzadziej, do 1 h |
| `GET /api/v1/tasks/{id}/comments` | Vikunja | jak wyżej | 10 s | razem z listą zadań Wise One |
| `GET /api/v1/tasks/{id}` | Vikunja | jak wyżej | 10 s | przed zamknięciem zadania albo cofnięciem nowego |
| `GET /api/v1/projects` | Vikunja | jak wyżej | 10 s | razem z listą zadań Wise One, najwyżej raz na godzinę |
| `PUT /api/v1/projects/{id}/tasks` | Vikunja | jak wyżej, token z prawem tworzenia zadań | 10 s, treść odpowiedzi 15 s | od razu (gdy w `auto_actions`, z „Cofnij”) albo po kliknięciu „Tak”; bez ponawiania |
| `POST /api/v1/tasks/{id}` | Vikunja | jak wyżej, token z prawem edycji zadań | 10 s, treść odpowiedzi 15 s | po potwierdzeniu zamknięcia zadania (`task_close`) albo po „Cofnij” dla nowo dodanego zadania; bez usuwania |
| `POST /api/template` | Home Assistant | token długoterminowy: plik `[wise_one] ha_token_file` | 3 s, treść odpowiedzi 4 s | przed odpowiedzią w rozmowie na pulpicie, najwyżej raz na 20 s; po błędzie przerwa 60 s |
| `POST /api/services/light/{service}` | Home Assistant | jak wyżej | jak wyżej | na prośbę właściciela: od razu (gdy `light` jest w `auto_actions`, z „Cofnij”) albo po kliknięciu „Tak”; ponawiane raz, gdy światło odpowiada, a stan się nie zmienił |
| `GET /api/states/{entity_id}` | Home Assistant | jak wyżej | jak wyżej | do 3 razy po przełączeniu światła |
| `GET /api/v1/repos/{full}/actions/runs` | Forgejo | plik `[builds] token_file`, inaczej `FORGEJO_API_KEY` (ze środowiska albo z `.env.local` instalacji afterlife) | 10 s | `[builds] interval`, 30 s |
| `GET /api/v1/repos/{full}/actions/runs/{id}/jobs` | Forgejo | jak wyżej | 8 s | jak wyżej |
| `POST /api/v1/repos/{full}/actions/runs/{id}/rerun` | Forgejo | jak wyżej, token z prawem uruchamiania Actions | 12 s, treść odpowiedzi 15 s | tylko po potwierdzeniu właściciela (i odcisku palca w telefonie); nigdy ze stacji |
| `GET /api/v1/repos/{full}/tags` | Forgejo | jak wyżej | 5 s | jak wyżej |
| `GET /api/v1/repos/{full}/contents/{path}` | Forgejo | jak wyżej | 5 s | tylko gdy nie ma wersji z tagu ani z tytułu |
| `GET /api/v1/admin/actions/runners` | Forgejo | jak wyżej (token administratora) | 8 s | jak wyżej |
| `GET /api/v1/user/actions/runners` | Forgejo | jak wyżej | 8 s | gdy trasa administratora odmówi |
| `GET /api/v1/admin/actions/runners/jobs` | Forgejo | jak wyżej (token administratora) | 8 s | jak wyżej |
| `GET /api/v1/user/actions/runners/jobs` | Forgejo | jak wyżej | 8 s | gdy trasa administratora odmówi |
| `GET /api/v1/repos/{full}/actions/runs/{id}` | Forgejo | jak wyżej | 8 s | raz na przebieg, który wszedł do kolejki; najwyżej 12 na odczyt |
| `GET /api/oauth/usage` | Anthropic (nieudokumentowane) | token OAuth Claude Code z `[claude] credentials`, tylko odczyt | 10 s | `[claude] interval`, 60 s; po HTTP 429 do 900 s |

Adres ariku.pl to `[afterlife] base_url`, Vikunji `[wise_one] vikunja_url` (puste = wyłączone), Home
Assistanta `[wise_one] ha_url` (puste = wyłączone), Forgejo
`[builds] forgejo_url`, łącza pamięci `[wise_one] link_url` (puste = wyłączone). Odpowiedź z kodem spoza 2xx to błąd `HTTP <kod> <message|error>`; przekierowań klient nie śledzi (token zostaje przy adresie, dla którego był). Inwentarz, status
updatera i limity AI po nieudanym odświeżeniu zostawiają ostatni dobry wynik; reszta jak w swojej sekcji.
„Wiek” danych liczy się od ostatniego udanego pobrania. Przy trwającej awarii rośnie, a obok widać komunikat błędu.

## ariku.pl: inwentarz (`/api/infra/inventory`)

Kod: `piwnica_dashboard/collect/updates.py`. Panel „updates” i `piwnica-dashboard updates`.

| Pole | Typ | Do czego | Gdy brak |
|---|---|---|---|
| `generatedAt` | ISO 8601 | wiek danych, gdy nie jest znana chwila pobrania | bez wieku |
| `items` | lista obiektów | wiersze panelu | „inventory is empty” |
| `items[].status` | `critical`, `attention`, `update`, `stale`, `unknown`, `ok` | kolejność, liczniki, kolor | nie liczy się w licznikach, ląduje na końcu |
| `items[].kind` | tekst (`host`, `router`, `service`, `lxc`, …) | filtr `focus = "security"` i skrót typu | `?`, traktowane jak rutynowe |
| `items[].id` | tekst; `cs:…` = aplikacja community-scripts | filtr i nazwa zastępcza | |
| `items[].name` | tekst | nazwa w wierszu | `id`, a bez niego `?` |
| `items[].reason` | tekst albo null | opis po prawej | wersja albo status |
| `items[].version`, `latestVersion` | tekst albo null | opis i wypis w terminalu | pomijane |
| `items[].pendingUpdates` | liczba albo null | przechodzi do danych panelu | pomijane |
| `items[].os` | tekst albo null | przechodzi do danych panelu | pomijane |

Liczniki Piwnica liczy sama z `items`; `counts`, `events` i `securityUpdates` z odpowiedzi nie są czytane.
Gdy usługa nie odpowiada: „connecting…” albo treść błędu, a po pierwszym udanym pobraniu zostaje stara lista
z błędem w stopce. Bez tokenu panel mówi, jak go założyć.

<!-- przyklad: inventory -->
```json
{
  "generatedAt": "2026-01-05T12:00:00Z",
  "counts": {"critical": 0, "attention": 1, "update": 0, "stale": 0, "unknown": 0, "ok": 1},
  "items": [
    {"id": "svc:przyklad", "kind": "service", "name": "Przykładowa usługa", "status": "attention",
     "reason": "dostępna 2.0", "version": "1.0", "latestVersion": "2.0", "pendingUpdates": null, "os": null},
    {"id": "lxc:900", "kind": "lxc", "name": "przykladowy-kontener", "status": "ok",
     "reason": null, "version": "3.1", "latestVersion": null, "pendingUpdates": 0, "os": "debian"}
  ],
  "events": []
}
```

## ariku.pl: status updatera (`/api/infra/system-updater/status`)

Kod: `piwnica_dashboard/collect/updater_status.py`. Linia nad listą w panelu „updates”.

| Pole | Typ | Do czego | Gdy brak |
|---|---|---|---|
| `configured` | bool | | uznane za `true` |
| `current` | obiekt albo null | ostatni lub trwający przebieg | „apt updater: no runs yet” |
| `current.state` | `running`, `succeeded`, `failed`, `stale` | kolor i opis; `running` skraca odpytywanie | inna wartość = brak przebiegu |
| `current.kind` | `check`, `apply` | „check” albo „install” | „check” |
| `current.id` | tekst | | null |
| `current.startedAt`, `finishedAt` | ISO 8601 | ile trwa i kiedy się skończył | bez czasu |
| `current.durationSeconds` | liczba | czas zakończonego przebiegu | bez czasu |
| `current.stage.target`, `stage.message` | tekst | etap trwającego przebiegu | bez etapu |
| `current.error` | tekst albo null | powód porażki | bez opisu |
| `current.logTail` | lista tekstów | ostatnie linie logu | bez logu |
| `targets[].key` | tekst | cel | wpis pomijany |
| `targets[].name`, `state`, `error`, `at` | tekst; `state`: `running`, `succeeded`, `failed`, `unknown` | kwadracik na cel | `key`, `unknown` |
| `lastCheck.at`, `pendingTargets`, `securityUpdates` | ISO 8601, liczby | „N to update, M security” | bez dopisku |

Gdy usługa nie odpowiada: „apt updater: <błąd>” przed pierwszym pobraniem, potem stary stan. HTTP 501 znaczy,
że serwer nie ma ustawionego tokenu, 401 zły token, 429 za częste pytanie.

<!-- przyklad: updater -->
```json
{
  "generatedAt": "2026-01-05T12:00:00.000Z",
  "configured": true,
  "current": {"id": "przyklad-1", "kind": "apply", "state": "failed",
              "startedAt": "2026-01-05T11:00:00.000Z", "finishedAt": "2026-01-05T11:03:00.000Z",
              "durationSeconds": 180, "stage": null, "error": "apt zakończył się błędem",
              "logTail": ["[host] przykładowa linia logu"]},
  "lastCheck": {"id": "przyklad-0", "state": "succeeded", "at": "2026-01-05T10:00:00.000Z",
                "pendingTargets": 2, "securityUpdates": 1},
  "targets": [{"key": "host", "name": "Host", "state": "failed", "runId": "przyklad-1",
               "at": "2026-01-05T11:03:00.000Z", "error": "apt zakończył się błędem"}]
}
```

## ariku.pl: „co teraz” (`/api/companion/now`)

Kod: `AfterlifeCollector.fetch_now` i `Dashboard.draw_now` (`draw.py`). Ten sam plan co w aplikacji na telefonie.

| Pole | Typ | Do czego | Gdy brak |
|---|---|---|---|
| `now` | lista, pierwsza = główna | tytuł i dwie zapasowe | „nothing urgent” |
| `now[].quest.title` | tekst | tytuł | `?` |
| `now[].estimateMin` | liczba albo null | „~N min” | pomijane |
| `now[].reasons` | lista tekstów | do dwóch powodów | pomijane |
| `fixedSoon[].title`, `startAt` | tekst, ISO 8601 | „next fixed: … in …” | `?`, bez czasu; pusta lista = bez linii |
| `chaos.score`, `level`, `levelLabel` | liczba, `calm`/`busy`/`heavy`, tekst | pasek chaosu | bez paska; brak liczby = 0 |
| `chaos.biggest.label`, `count` | tekst, liczba | „most: …” | bez linii |
| `dayBar.pct`, `reservePct` | liczby | pasek dnia i zapas (panel od 200 px) | bez paska |
| `majster.level`, `percent`, `totalXp` | liczby | pasek poziomu na dole | `?`, 0; brak całego `majster` = bez paska |

Gdy usługa nie odpowiada, cały panel pokazuje błąd (stary plan nie zostaje na ekranie). Bez tokenu: instrukcja,
jak go założyć.

<!-- przyklad: now -->
```json
{
  "generatedAt": "2026-01-05T12:00:00.000Z",
  "now": [
    {"quest": {"uid": "q1", "title": "Przykładowe zadanie"}, "estimateMin": 25, "reasons": ["termin dziś"]},
    {"quest": {"uid": "q2", "title": "Zapasowe zadanie"}, "estimateMin": null, "reasons": []}
  ],
  "fixedSoon": [{"uid": "q3", "title": "Przykładowe spotkanie", "startAt": null}],
  "chaos": {"score": 34, "level": "busy", "levelLabel": "sporo w powietrzu",
            "biggest": {"label": "3 rzeczy po terminie", "count": 3}},
  "dayBar": {"pct": 60, "reservePct": 20},
  "majster": {"level": 4, "percent": 37, "totalXp": 1234}
}
```

## Luneta: stan gry (`/api/luneta/state`) i pliki agenta

Kod: `collect/afterlife.py` (`game_view`). Najpierw lokalny stan agenta, z tokenem także serwer; wygrywa nowszy.

| Pole | Typ | Do czego | Gdy brak |
|---|---|---|---|
| `game` | tekst | nazwa gry | `?` |
| `resetAt.daily`, `resetAt.weekly` | ISO 8601 | odliczanie; po minionym resecie liczone co dobę i co tydzień; tygodniowego panel dziś nie rysuje | `--` |
| `tasks[].period`, `done`, `priority` | tekst, bool, tekst | „daily N/M” (tylko `daily`) i kolor przy `critical` | zadanie bez `period` nie liczy się |
| `tasks[].optional` | `true` | nie jest dniówką, nie liczy się jako zaległość | zwykłe zadanie |
| `tasks[].resetAt` | ISO 8601 | zadanie z własnym zegarem: po tej chwili znów niezrobione | zegar gry |
| `currencies[].premium`, `key`, `label`, `pullCost` | bool, tekst, tekst, liczba | waluta premium; liczby losowań z `pullCost` panel dziś nie rysuje | bez `premium` bez waluty, bez `label` `key` |
| `lastSnapshots[].currency`, `amount` | tekst, liczba | ilość waluty | bez ilości |
| `events[].name`, `endsAt` | tekst, ISO 8601 | najbliższy koniec eventu | `?`; event bez `endsAt` pomijany |
| `advice[].text`, `weight` | tekst, liczba | najważniejsza rada; przechodzi do danych, panel jej dziś nie rysuje | bez rady |

Gdy serwer nie odpowiada, zostaje lokalny stan agenta, a panel nie pokazuje błędu.

`period` i `tasks[].periodKey` nie są czytane: serwer podaje każde zadanie raz, w jego bieżącym okresie, a zadanie
z własnym zegarem ma inny klucz niż gra.

<!-- przyklad: state -->
```json
{
  "game": "blue_archive",
  "period": {"daily": "2026-01-05", "weekly": "2026-W02"},
  "resetAt": {"daily": "2026-01-05T19:00:00.000Z", "weekly": "2026-01-11T19:00:00.000Z"},
  "tasks": [
    {"period": "daily", "periodKey": "2026-01-05", "done": true, "priority": "critical"},
    {"period": "daily", "periodKey": "2026-01-04", "done": false, "priority": "critical",
     "resetAt": "2026-01-06T05:00:00.000Z"},
    {"period": "daily", "periodKey": "2026-01-05", "done": false, "optional": true}
  ],
  "currencies": [{"key": "gems", "label": "Klejnoty", "premium": true, "pullCost": 120}],
  "lastSnapshots": [{"currency": "gems", "amount": 1300}],
  "events": [{"name": "Przykładowy event", "endsAt": "2026-01-08T10:00:00.000Z"}],
  "advice": [{"text": "Przykładowa rada", "weight": 5}]
}
```

Bez sieci, z katalogu danych Lunety (to też kontrakt, tylko z agentem na tym komputerze):

- `luneta.db`: `state_cache(game, data, fetched_at)` (`data` = powyższy dokument, ale tylko z polami, które zna
  agent, `fetched_at` w ms). Agent nie zna `tasks[].optional` ani `tasks[].resetAt`: dopóki ich nie doda, przy
  stanie z jego pamięci zadanie `optional` liczy się jak zwykłe, a zadanie z własnym zegarem według zegara gry.
  Do tego `kv(key, value)` z kluczami `analysis_agent`, `analysis_speech_remote`, `analysis_agent_tandem`.
- `analiza.db.progress.json`: `running`, `paused`, `index`, `of`, `done`, `errors`, `stage`, `etaS`,
  `mediaDoneS`, `mediaTotalS`, `nodes`, `node`, `peer`, `by_scan`, `pid`. Bez pliku: tabela `recordings(status, duration)`
  z `analiza.db`.
- `logs/luneta.log`: linie `[<czas UTC>…]` z tekstem `heartbeat ok` albo `tray: quit`.

## ariku.pl: pamięć Wise One (`/api/luneta/wise-one/memory`)

Kod: `piwnica_dashboard/memory_link.py` (`view` czyta odpowiedź, `body` składa zapytanie).

**Stan: propozycja z zadania #1546, serwer tej trasy jeszcze nie ma.** Klient działa dopiero po wpisaniu
`[wise_one] link_url`, a po odpowiedzi 404 pyta ponownie za godzinę.

Po co: rozmowa z Wise One na pulpicie i jej rozmowy z właścicielem gdzie indziej (Discord) mają jedną pamięć.
Tylko główny właściciel: inne konto dostaje 403, a klient po 401 albo 403 milknie do restartu dashboardu.
Tylko przez https (zwykłe http wyłącznie do tego samego komputera).

`GET`, czytane pola:

| Pole | Typ | Do czego | Gdy brak |
|---|---|---|---|
| `persona` | tekst | prompt systemowy, gdy `[wise_one] persona_file` jest puste | persona z pliku albo zwykła |
| `lessons[]` | tekst albo `{text}`, od najstarszej | sekcja „lekcje” w wiadomości do modelu: 30 ostatnich, każda do 300 znaków | bez sekcji |
| `summaries[]` | tekst albo `{at, text}`, `at` ISO 8601 | sekcja „streszczenia”: 3 ostatnie, każde do 1200 znaków | bez sekcji; bez `at` bez daty |
| `recent[]` | `{at, you, she, source}`, od najstarszej | wymiany spoza pulpitu między ostatnimi rozmowami: 10 ostatnich | bez nich; wpis bez `you` albo `she` pomijany |
| `recent[].source` | `discord`, `desktop`, … | dopisek miejsca („na Discordzie”); `desktop` to wymiana wysłana z pulpitu, pomijana, bo jest w lokalnym dzienniku | „poza pulpitem” |

`POST`, wysyłane pola (odpowiedź: dowolna treść z kodem 2xx, klient jej nie czyta):

| Pole | Typ | Znaczenie |
|---|---|---|
| `turns[]` | `{at, you, she}`, `at` ISO 8601 UTC | wymiany z pulpitu (i z telefonu, gdy rozmawiał z tym komputerem) po ostatniej wysłanej, najwyżej 20 w zapytaniu; `you` do 1000 znaków, `she` do 1200. Ta sama wymiana (to samo `at`) może przyjść drugi raz i serwer ma ją pominąć |
| `notes[]` | `{at, text}` | pełna lista tego, co właściciel kazał jej zapamiętać na pulpicie (do 60 pozycji po 200 znaków); zastępuje poprzednią listę z pulpitu |

Wymiany sprzed włączenia łącza nie są wysyłane. Gdy serwer nie odpowiada, rozmowa działa dalej na lokalnej
pamięci i na ostatniej odpowiedzi serwera (plik `wise-one-link.json`, tylko dla właściciela), a niewysłane
wymiany idą przy kolejnej odpowiedzi. Po błędzie sieci albo serwera przerwa trwa 300 s, po odmowie (kod 3xx
albo 4xx poza 408 i 429) 1 h.

Granice po stronie klienta: odpowiedź jest czytana do 1 MiB i nie dłużej niż dwa razy `[wise_one] link_timeout`
(domyślnie 4 s); dłuższa albo wolniejsza to błąd jak każdy inny. Czas, który nie jest datą albo wypada poza
lata 1970-2099, jest pomijany (wpis zostaje bez daty). Dashboard i `piwnica-dashboard talk --here` wysyłają po
kolei, nigdy dwa zapytania naraz, więc starsza lista `notes` nie przyjdzie po nowszej.

<!-- przyklad: memory -->
```json
{
  "persona": "Przykładowa persona: życzliwa i konkretna.",
  "lessons": ["Odpowiadaj krótko.", {"text": "W piątki właściciel nie pracuje."}],
  "summaries": [{"at": "2026-01-04T20:00:00.000Z", "text": "Rozmowa o planie na tydzień."}],
  "recent": [
    {"at": "2026-01-05T10:00:00.000Z", "you": "Przykładowe pytanie", "she": "Przykładowa odpowiedź",
     "source": "discord"},
    {"at": "2026-01-05T11:00:00.000Z", "you": "Pytanie z pulpitu", "she": "Odpowiedź z pulpitu",
     "source": "desktop"}
  ]
}
```

<!-- przyklad: memory-post -->
```json
{
  "turns": [{"at": "2026-01-05T11:00:00.000Z", "you": "Pytanie z pulpitu", "she": "Odpowiedź z pulpitu"}],
  "notes": [{"at": "2026-01-05T09:00:00.000Z", "text": "Przykładowa notatka"}]
}
```

## Telefon: rozmowa z Wise One

Kod: `piwnica_dashboard/phone.py`. Tu serwerem jest Piwnica, a pyta aplikacja Companion właściciela. Działa dopiero
po wpisaniu `[wise_one] phone_listen` (adres tego komputera w sieci domowej, port domyślnie 8791).

Tylko dla właściciela: po drugiej stronie jest `claude -p` (albo `agy` dla Gemini) na jego logowaniu. Każde zapytanie niesie
`Authorization: Bearer <token>` z pliku `[wise_one] phone_token_file` (albo osobnego `[wise_one] phone_station_token_file`
dla lekkiej stacji głosowej) i przychodzi z adresu prywatnego (dom albo VPN). Token i kod QR
`companion://wise-one?url=…&token=…` robi `piwnica-dashboard phone` (`--stacja` dla tokenu stacji, `--new` unieważnia
poprzedni). To zwykłe HTTP: portu nie przekierowuje się do internetu.

`GET /wise-one/status`: czy dom odpowiada, jaka jest rola tokenu (`phone` albo `stacja`), jakie modele można wybrać
(pełna lista `models` i trzy skróty `quickModels`: Neon / Sonnet / Opus) oraz aktywne akcje.

<!-- przyklad: phone-status -->
```json
{
  "ok": true, "name": "Wise One", "role": "phone", "model": "claude-sonnet-5-6",
  "models": [
    {"id": "claude-sonnet-5-6", "label": "Sonnet 5.6"},
    {"id": "gemini-4-neon-low", "label": "Gemini 4 Neon (low)"},
    {"id": "gemini-4-neon-medium", "label": "Gemini 4 Neon (medium)"},
    {"id": "gemini-4-neon-high", "label": "Gemini 4 Neon (high)"},
    {"id": "claude-opus-5-6", "label": "Opus 5.6"},
    {"id": "claude-haiku-5-5", "label": "Haiku 5.5"},
    {"id": "claude-fable-5-2", "label": "Fable 5.2"}
  ],
  "quickModels": [
    {"key": "neon", "id": "gemini-4-neon-low", "label": "Neon"},
    {"key": "sonnet", "id": "claude-sonnet-5-6", "label": "Sonnet"},
    {"key": "opus", "id": "claude-opus-5-6", "label": "Opus"}
  ],
  "stt": false, "homeActions": [], "autoActions": []
}
```

`POST /wise-one/talk`, treść do 128 KiB. Odpowiedź trwa zwykle kilka sekund, najdłużej `[wise_one] talk_timeout` (90 s)
razem z próbą drugiego modelu i z pytaniem o światła i Genesis. Telefon czeka 95 s od wysłania: akcja, która mogłaby
nie zdążyć przed tym czasem, nie robi się sama, tylko jest propozycją.

| Pole | Typ | Znaczenie |
|---|---|---|
| `said` | tekst, do 1000 znaków | co powiedział właściciel; wymagane |
| `rules` | tekst, do 12 000 znaków | ściąga aplikacji: jak działa i jak zapisywać jej akcje; trafia do promptu systemowego |
| `context` | tekst, do 16 000 znaków | co pokazuje telefon; trafia do wiadomości jako dane. Bez modułu „Życie”: pilnuje tego aplikacja |
| `model` | tekst | jeden z `models[].id`; puste = `model` ze statusu |
| `voice` | bool (opcjonalne) | `true` w rozmowie głosowej: krótsze odpowiedzi do przeczytania na głos (1–2 zdania, bez numerów) i odgadywanie nazw przekręconych przez rozpoznawanie mowy |
| `gameServers` | tablica (opcjonalne) | lista serwerów gier z `canRestart` z telefonu (pomijana dla tokenu stacji) |

Dłuższy tekst jest przycinany. Historii rozmowy telefon nie wysyła: Wise One ma ją w swoim dzienniku, wspólnym
z pulpitem.

<!-- przyklad: phone-talk -->
```json
{"said": "Dodaj mi na jutro pranie.", "rules": "add_quest: pole line", "context": "Czas: 2026-01-05 12:00", "model": "claude-sonnet-5-6"}
```

<!-- przyklad: phone-answer -->
```json
{
  "ok": true, "text": "Proponuję jutro o 18.", "mood": "happy",
  "actions": [{"kind": "add_quest", "line": "jutro o 18 pranie 15m #dom"}],
  "homeActions": [], "autoActions": [],
  "note": null, "model": "claude-sonnet-5-6", "modelLabel": "Sonnet 5.6", "ms": 2400
}
```

`actions[]` to propozycje akcji w samej aplikacji, najwyżej 8. `autoActions[]` to drobne akcje z `[wise_one] auto_actions`
(najwyżej 2 na odpowiedź, tylko spośród `light`, `remind`, `task`, `genesis_note`, `find_phone`) wykonane od razu z wynikiem od kodu
i flagą `canUndo` (`genesis_note` zawsze `canUndo: false`, a gdy odpowiedź czytała strony WWW, notatka czeka na dotknięcie w `homeActions[]`).
Prośba, której komputer nie może spełnić (nieznane światło, pora, która minęła), też jest w `autoActions[]`: dowolny rodzaj, `ok: false`
i powód w `message`. Porażki telefon pokazuje, a w rozmowie głosowej także mówi. `POST /wise-one/undo` z `{"id": "<id>"}` cofa jedną taką
akcję (przypomnienie usuwa ze stanu, światło wraca do poprzedniego stanu, nowe zadanie w Vikunji zamyka bez usuwania, `find_phone` przestaje dzwonić).
`find_phone` dzwoni na zgubiony telefon poleceniem z `[wise_one] find_phone_command` (bez niego rodzaju nie ma na liście);
z odpowiedzi modelu nic do polecenia nie trafia. Może go użyć także stacja.

`homeActions[]` to zweryfikowane propozycje akcji wymagających dotknięcia (`thread`, `thread_reply`, `task_close`,
`build_rerun`, `game_restart`, a także akcje wyłączone z `auto_actions`), najwyżej 4, zapisane po stronie komputera
z 15-minutowym czasem ważności. Dla `thread` obiekt niesie `model` i `models[]`, a `thread`, `thread_reply`, `build_rerun` i `game_restart`
flagę `requiresBiometric: true` (a dla `game_restart` również `clientSide: true` i `target`, bo restart wykonuje sama
aplikacja). Zatwierdzenie dotknięciem wysyła `POST /wise-one/act` z `{"id": "<id>"}` (opcjonalnie `model` dla `thread`
albo `clientResult` dla `game_restart`; wykonanie jednorazowe, z pełnym wpisem w `wise-one-actions.jsonl`).
Po 502 tę samą akcję można zatwierdzić jeszcze raz, chyba że komunikat mówi, że mogła się jednak udać: wtedy drugie
dotknięcie dostaje 404, żeby nic nie powstało dwa razy. Wyjątek to `light`: światło można zatwierdzić jeszcze raz także po
niepewnym wyniku, bo powtórka niczego nie dubluje. Nieudane `undo` zawsze można powtórzyć. `game_restart` bez
`clientResult` dostaje 400 i zostaje do zatwierdzenia. `clientResult` to `{"ok": bool, "message": tekst, "unsure": bool}`;
`unsure: true` znaczy, że serwer mógł się jednak zrestartować (w dzienniku: nie wiadomo). Po `ok: false` tę samą akcję
można zatwierdzić jeszcze raz, z wynikiem następnej próby.
Token stacji (`role: "stacja"`) nie dostaje `thread`, `thread_reply`, `build_rerun`, `game_restart` ani `/wise-one/transcribe` (403 `station_forbidden`).

`POST /wise-one/waiting`: telefon pyta co ok. 15 minut (dom albo VPN), po otwarciu aplikacji i zaraz po rozmowie, która mogła
zmienić przypomnienia. Jedno zapytanie w obie strony: oddaje odpowiedzi na przypomnienia, które zadzwoniły w telefonie,
i odbiera aktualną listę. Telefon dzwoni potem sam, także bez sieci. Token stacji dostaje 403 `station_forbidden`.

<!-- przyklad: phone-waiting -->
```json
{"rings": true, "answered": [{"id": "p-1767610800-1", "at": 1767614400}, {"id": "p-1767610800-2", "at": 1767614400, "again": 1767615000}]}
```

| Pole | Typ | Znaczenie |
|---|---|---|
| `rings` | bool | telefon może zadzwonić (ma zgodę na powiadomienia). Tylko wtedy Wise One mówi, że przypomni „na pulpicie i w telefonie”: przy ustawionym w telefonie przez godzinę od ostatniego zapytania, przy ustawionym gdzie indziej przez 20 minut i dla pory za co najmniej 20 minut |
| `answered[]` | `{id, at, again}`, do 100 | odpowiedź właściciela w telefonie: `at` to pora, na którą przypomnienie dzwoniło (z poprzedniej odpowiedzi), `again` nowa pora („za 10 minut”); bez `again` przypomnienie jest załatwione i znika też z pulpitu. Gdy na pulpicie zmieniło się w międzyczasie, wpis jest pomijany. Powtórka niczego nie psuje. Gdy odpowiedź komputera zginie, telefon poznaje po `reminders[].at` równym swojemu `again`, że jego wpis doszedł |

<!-- przyklad: phone-waiting-answer -->
```json
{
  "ok": true,
  "reminders": [{"id": "p-1767610800-2", "text": "Zadzwonić do serwisu", "at": 1767615000}],
  "threads": [{"id": "th-1", "run": "run-7", "kind": "question", "title": "Poprawki panelu", "project": "Przykład",
               "link": "https://app.t3.codes/threads/env-1/th-1", "at": 1767610000}]
}
```

`reminders[]` to pełna lista (czasy w sekundach epoki): czego na niej nie ma, tego telefon już nie przypomina. `threads[]` to wątki
T3 Code, które czekają na właściciela co najmniej 5 minut: pytanie albo zgoda (`question`), plan (`plan`), porażka (`failed`);
najwyżej 8, bez tych, które odłożył albo otworzył w dymku, i bez zakończonych (dymek bez odpowiedzi niczego nie odkłada). `null` znaczy, że komputer nie wie (T3 Code nie odpowiada).
Błędy: 503 `no_home` (bez Wise One na pulpicie) i 503 `state` (nie zapisano odpowiedzi; telefon odda je następnym razem).

`POST /wise-one/transcribe` przyjmuje krótkie nagranie audio (WAV/M4A/OGG/WEBM, do 4 MiB) z telefonu,
rozpoznaje je lokalnie przez `faster-whisper` (`stt.py`) i zwraca `{"ok": true, "text": "…", "ms": 2300}`
(nagranie jest kasowane natychmiast po transkrypcji). `GET /wise-one/status` podaje dodatkowo `stt: true|false`
oraz listy aktywnych `homeActions[]` i `autoActions[]`. Wymaga `[wise_one] stt_python` i `stt_models_dir`; podczas gry
odmawia (503 `stt_off`), żeby nie zabierać jej procesora.

`note` mówi, co odpowiedź zmieniła w trwałej pamięci. `model` bywa inny niż wybrany, gdy tygodniowy limit jest
bliski (`limit_gate`) albo zadziała zapasowy model (`talk_fallback`) — wtedy dochodzą pola `requestedModel` oraz
`replacedNote` (np. `"zamiast Opusa"`).

Błąd to `{"ok": false, "error": "<słowo>", "message": "<zdanie po polsku>"}`: 400 `bad_request`, `unknown_model`
albo `client_side_action`, 401 `bad_token`, 403 `not_home` albo `station_forbidden`, 404 `not_found`, `unknown_action`
albo `unknown_undo`, 411 i 413 za duże zapytanie albo bez długości, 429 `busy` (jedno pytanie albo transkrypcja naraz),
502 `action_failed` albo `undo_failed`, 503 `no_answer` / `stt_off` / `stt_error`, 500 `internal`.

## Vikunja

Kod: `collect/vikunja.py`. Czytane pola zadania: `id`, `title`, `description` (HTML; szukane „Kto bierze: sesja w
repo …”), `due_date`, `done`, `done_at`, `priority`, `project_id`, `created`, `updated`; komentarza: `created`,
`comment` (zaczyna się od „biorę” albo „oddaję”). Brak pola = zadanie bez terminu albo niewybrane. Bez tokenu
albo przed pierwszą udaną odpowiedzią: Wise One pyta tylko o wątki T3 Code, kowadło milczy.

Projekty: `id`, `title`, `is_archived` (bez archiwalnych i bez widoków z `id` poniżej zera); bez nich Wise One nie
proponuje zadań. Zapis to nowe zadanie (`PUT /api/v1/projects/{id}/tasks`: `{"title": tekst, "description": HTML}`)
oraz oznaczenie zadania jako zrobione (przy zamykaniu po potwierdzeniu lub cofaniu nowo dodanego zadania):
`GET /api/v1/tasks/{id}`, a potem `POST` tego samego zadania w całości ze zmienionym `done`, bo Vikunja czyści pola,
których w zapisie nie ma. Kod 4xx to odmowa; 5xx, przekroczony czas albo odpowiedź bez `id` znaczą
„nie wiadomo, czy powstało”: dashboard nie ponawia, tylko prosi o sprawdzenie. Usuwania zadań w kodzie nie ma.

## Home Assistant

Kod: `collect/home.py`. Tylko światła, dla Wise One. Szablon wysłany na `/api/template` niczego nie zmienia i zwraca
listę encji `light.*` (przykład niżej): `id`, `name` i `area` (nazwa i pokój, idą do modelu), `state` (`on`, `off`,
wszystko inne = niedostępne i nie do przełączenia). Encja o `id` spoza `light.*` jest pomijana.

Zapis: `light/turn_on` albo `light/turn_off` z treścią `{"entity_id": "light.…"}`, jedno światło naraz. Potem
dashboard czyta `state` tego światła i dopiero zgodny stan nazywa sukcesem. Kod 4xx to odmowa; 5xx i przekroczony
czas znaczą „polecenie mogło dojść”. Innych usług, encji i ustawień Home Assistanta w kodzie nie ma. Token ma
wszystkie prawa konta, na którym powstał, więc ograniczenie do świateł jest tylko po stronie dashboardu.
Bez tokenu albo gdy Home Assistant nie odpowiada, Wise One mówi, że nie widzi świateł, a reszta rozmowy działa.

<!-- przyklad: lights -->
```json
[
  {"id": "light.przyklad", "name": "Przykładowe światło", "area": "Salon", "state": "off"},
  {"id": "light.przyklad_2", "name": "Lampka", "area": null, "state": "unavailable"}
]
```

## Forgejo

Kod: `collect/builds.py`, panel „builds”. Czytane: `workflow_runs[]` (`id`, `status`, `prettyref`, `title`,
`commit_sha`, `started`, `stopped`, `created`, `workflow_id`), tagi `[].name`, joby `[]` (`name`, `status`),
`contents.content` (base64 z `package.json` albo `build.gradle.kts`), runnery `[]` albo `runners[]`
(`name`, `status`: `active`/`idle`). Brak przebiegów: „no runs”; błąd repo: wiersz ze statusem `error`; brak prawa
do listy runnerów: linia runnerów znika.

Kolejka (pole `queue`, wszystkie repo): zadania `[]` (`id`, `run_id`, `attempt`, `name`, `status`: `running`/`waiting`,
`needs`, `runs_on`, `owner_id`, `repo_id`, `html_url`), przebieg (`prettyref`, `created`, `started`, `updated`), runnery
także `labels`, `owner_id`, `repo_id`. Forgejo nie podaje czasu pojedynczego zadania: bez `needs` liczy się `created`
przebiegu, po innych zadaniach i po ponowieniu `updated` przebiegu z pierwszego odczytu albo chwila, gdy dashboard je
zobaczył. `null` (albo brak listy) = pusta kolejka; błąd = `queue: null` i dotychczasowy widok. „Brak runnera” tylko
z pełnej listy administratora. Odnośnik spoza `[builds] forgejo_url` jest pomijany.

## Claude (Anthropic)

Kod: `collect/claude.py`, panel „ai limits”. Endpoint nieudokumentowany, więc każde pole jest opcjonalne:
`limits[]` (`kind`, `percent` / `percent_precise`, `severity`, `resets_at`, `scope`) albo starsze okna
`five_hour`, `seven_day`, `seven_day_opus`, `seven_day_sonnet` (`utilization`, `resets_at`); `extra_usage`,
`weekly_scoped_shares[]`, `seven_day_breakdown.rows[]`. Po wygaśnięciu tokenu zostają ostatnie liczby.

## Poza `/api/`

Te źródła też mogą się zmienić po cichu; każde przy błędzie pokazuje go w swoim panelu albo znika.

| Źródło | Co czytane | Dostęp |
|---|---|---|
| Proxmox VE (`/api2/json/…`) | węzeł, goście, storage, dyski, SMART, zadania i harmonogram kopii | plik `[proxmox] token_file`, przypięty certyfikat; skan gości przez SSH |
| ComfyUI (`/queue`, `/system_stats`) | kolejka i VRAM | bez tokenu, lokalnie |
| ChatGPT / Codex | `rate_limit` | token z `[claude] codex_credentials` |
| GitHub Copilot | `quota_snapshots` | `gh auth token` |
| Antigravity | `agy usage --json`, a dla kont proxy skrypt przez SSH | logowanie `agy`, klucz SSH |
| T3 Code | baza stanu `statev2.sqlite` (tylko odczyt), `environment-id` | plik lokalny |
| `[infra] url` | dowolny serwer o kształcie z README („homelab alerts”) | `[infra] token` |

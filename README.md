# Пасиште

Мобилна Vue PWA апликација што прикажува вистински состојби од Firebase и главен видео-пренос од камера. Апликацијата прикажува податоци од поврзаната Firebase фарма и камера.

## Структура

- `app/` — Vue, TypeScript, интерфејс и PWA.
- `backend/functions/` — доверливи Firebase Cloud Functions за AI внес и известувања.
- `backend/integration/python/` — Python клиент за AI мониторинг-сервисот.
- `firestore.rules` и `firestore.indexes.json` — Firestore пристап и индекси.
- `firebase.json` — Firebase Hosting, Functions и Emulator Suite конфигурација.

## Локално стартување

Потребни се Node.js 22 и npm.

```powershell
npm --prefix app install
Copy-Item app/.env.example app/.env.local
npm --prefix app run dev
```

Пополнете ги Firebase Web App вредностите во `app/.env.local` и поставете `VITE_USE_FIREBASE=true`. Без Firebase конфигурација, апликацијата не прикажува измислени податоци.

## Firebase поставување

1. Вклучете Email/Password Authentication и создајте Firestore база во Firebase Console.
2. Поставете го `.firebaserc` со project ID на Firebase.
3. Инсталирајте Functions зависности: `npm --prefix backend/functions install`.
4. Зачувајте `AI_INGESTION_SECRET` со `firebase functions:secrets:set AI_INGESTION_SECRET`.
5. Објавете правила и Hosting со `firebase deploy --only firestore,hosting`. Cloud Functions бараат Blaze план; објавете ги со `firebase deploy --only functions` откако ќе го овозможите планот.
6. Создајте Auth корисник и преку доверлив администраторски процес додајте `users`, `farms` и `farmMemberships` записи.

## AI мониторинг

Python сервисот испраќа heartbeat, incident и resolve настани кон `aiIngest`, користејќи ги `HERDWATCH_INGEST_URL` и `HERDWATCH_INGEST_SECRET`. Сервисот одредува кои крави се одвоени. Почетниот екран прикажува „Во стадото“ како `detectedCowCount - separatedCowCount`, и „Избегани од стадото“ како `separatedCowCount`.

Поставете една HTTPS адреса за главниот видео-пренос во администраторските поставки. Firestore носи само статус и метаподатоци, никогаш видео.

## Проверка

```powershell
npm --prefix app run build
npm run emulators
```

За проверка во Emulator Suite внесете тест-корисник и Firestore записи за вашата фарма.

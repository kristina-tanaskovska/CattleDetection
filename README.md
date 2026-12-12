# Пасиште

Мобилна Vue PWA апликација што прикажува вистински состојби од Firebase и главен видео-пренос од камера. Апликацијата прикажува податоци од поврзаната Firebase фарма и камера.

## Структура

- `app/` — Vue, TypeScript, интерфејс и PWA.
- `backend/functions/` — код за претходниот AI внесен endpoint; не се вклучува во Spark deployment.
- `backend/integration/python/` — Python клиент за AI мониторинг-сервисот.
- `firestore.rules` и `firestore.indexes.json` — Firestore пристап и индекси.
- `firebase.json` — Firebase Hosting, Firestore и Emulator Suite конфигурација.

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
3. Објавете правила и Hosting со `firebase deploy`.
4. За една сметка и една камера, создајте еден Auth корисник. Во Firestore поставете `users/{uid}` со `farmId` и `role`, една `farms/{farmId}` фарма и една `cameras/{cameraId}` камера со истиот `farmId`. Не е потребна посебна membership колекција.

## AI мониторинг

На Spark план Cloud Functions не се објавуваат. Кодот за директно поврзување на Azure Python сервисот со Firestore преку Firebase Admin SDK ќе се додаде посебно. Push-известувањата сè уште немаат услуга за испраќање. Сервисот одредува кои крави се одвоени. Почетниот екран прикажува „Во стадото“ како `detectedCowCount - separatedCowCount`, и „Избегани од стадото“ како `separatedCowCount`.

Поставете една HTTPS адреса за главниот видео-пренос во администраторските поставки. Firestore носи само статус и метаподатоци, никогаш видео.

## Проверка

```powershell
npm --prefix app run build
npm run emulators
```

За проверка во Emulator Suite внесете тест-корисник и Firestore записи за вашата фарма.

# Google Play zárt béta – teendők

Sorrend szerint. A ✋ jelű lépéseket neked kell megcsinálnod (fiók, fizetés, jogi nyilatkozat); ezeket nem végzem el helyetted.

1. ✋ **Fejlesztői fiók** létrehozása a Play Console-on (egyszeri regisztrációs díj; személyes vagy szervezeti fiók – a szervezeti más ellenőrzést kér).
2. **Védjegy-ellenőrzés a „Pulse” névre** a kiadás előtt (EUIPO / magyar SZTNH adatbázis, Play Store névütközés). Ez a legolcsóbb időszak a névváltásra. A „Pulse” nagyon gyakori név, ezért ez valós kockázat.
3. **Csomagnév és aláírás**: a végleges csomagnév `hu.pulseapp.pulse` (az `applicationId` beállítva; nem változtatható a Play első feltöltése után). Feltöltési kulcs: a `.jks` fájl és a jelszavai a repón kívül, a `android/key.properties` fájl hivatkozik rájuk (git-ignorált). A `build.gradle.kts` ebből ír alá; ha a fájl hiányzik, a debug kulcsot használja, ami a Playnek nem jó. ✋ A kulcs létrehozása és biztonságos mentése (jelszókezelő + második másolat) a te dolgod.
4. **Kiadási build**: `flutter build appbundle --release` (a Play AAB-t kér, nem APK-t) a produkciós beállításokkal, nem a staging-gel.
5. **Adatvédelmi tájékoztató** közzététele nyilvános URL-en (lásd `adatvedelmi_iranyelv_vazlat.md`); az URL kell a Play-ben.
6. **Adatbiztonsági űrlap** (Data safety) kitöltése: milyen adat, kinek megy tovább, titkosított-e, törölhető-e. A naptárnál: a naptárbejegyzések egyetlen válaszhoz mennek a nyelvi modellnek, tárolás nélkül; a Pulse-emlékeztetők a telefonon maradnak. [ELLENŐRIZENDŐ: hogyan kell a Play kategóriái szerint megadni az ilyen átmeneti feldolgozást; jogásszal/az aktuális Play-szabállyal egyeztetve]
7. **Tartalmi besorolás** és célközönség kitöltése.
8. **Engedélyek indoklása**: a mikrofon, névjegyek, telefon, értesítések, „asszisztens” szerep használatát a Play külön kérdezheti; minden engedélynek írott indoklása legyen. A jelenlegi lista és az indoklás alapja:
   - `RECORD_AUDIO`: hangparancs és tolmácsmód, csak ha te indítod.
   - `READ_CONTACTS`: „hívd fel Anyát” – a név feloldása számra, futásidőben kérjük.
   - `READ_CALENDAR`: „mi van holnap a naptáramban?” – csak a kérdezett napok bejegyzései (cím, idő, hely), egyetlen válaszhoz, tárolás nélkül; futásidőben kérjük, miután igent mondtál a kérdésre.
   - `SET_ALARM`: időzítő és ébresztő a telefon órájában.
   - `POST_NOTIFICATIONS` (Android 13+): Pulse saját emlékeztetői; futásidőben kérjük, az első emlékeztetőnél.
   - `SCHEDULE_EXACT_ALARM`: pontos időben szóló emlékeztető, ha a telefon engedi; ha nem, közelítő időzítés és nem kérünk többet. [ELLENŐRIZENDŐ: a Play ehhez külön nyilatkozatot kérhet; a kiadáskor nézd meg a Console aktuális feltételét]
   - `RECEIVE_BOOT_COMPLETED`: újraindítás után visszaállítja a függő emlékeztetőket.
   - `INTERNET`: a szerverrel való kapcsolat.
9. **Zárt tesztsáv** létrehozása, a tesztelők e-mail-listája vagy Google-csoport. ✋ (Megjegyzés: új személyes fiókoknál a Play előírhat minimális tesztelői létszámot és időtartamot a produkcióba lépéshez; a pontos feltételt a kiadáskor a Console mutatja, azt ellenőrizd.)
10. **Visszajelzés-gyűjtés**: egy rövid űrlap (lásd `beta_utmutato.md`) és egy hibabejelentési csatorna.
11. **Hibajelentés**: döntés: összeomlás-gyűjtésre a Play Console beépített Android vitals felülete szolgál, külön összeomlás-jelentő (pl. Sentry) nincs az appban, ezért nem megy külső szolgáltatónak adat és az adatvédelmi tájékoztató sem bővül. Újraértékelés, ha a béta alatt a Play statisztikája kevés a hibák megtalálásához.
12. **Visszavonási terv**: ha valami súlyos hiba derül ki, hogyan állítod le a tesztet (sáv leállítása, szerver oldali kapcsoló).

## Amit a kódban még meg kell csinálni a béta előtt (laptoppal)
- Éles hitelesítés (a mostani teszthitelesítés helyett).
- ~~Adatexport és -törlés a felhasználónak.~~ Kész a telefonos kipróbálásra és az éles adatbázis-migrációra várva (a Beállítások képernyőn: export, beszélgetések és emlékek törlése, kijelentkezés, fiók törlése).
  - Előfeltétel a fiók törléséhez: a `20261129000100_delete_own_account.sql` migráció lefut a Supabase-projekten. Enélkül a „Delete my account" hibát ad.
  - ✋ A Google Play a fiók törléséhez az appon belüli út mellett egy nyilvános weboldalt is kér (leírás, hogyan kérhető a fiók és az adatok törlése). Ezt külön el kell készíteni és a Play Console adatbiztonsági űrlapján megadni.
  - Nyitott: a feltöltött dokumentumok emlékként tárolódnak, ezért az export és a törlés őket is érinti; a telefonon beütemezett Pulse-emlékeztetők viszont a telefonon maradnak a fiók törlése után.
- ~~Használati korlátok felhasználónként.~~ Kész a telefonos kipróbálásra és az éles adatbázis-migrációra várva.
  - Alapérték: 100 üzenet (a hangbeszélgetés minden megszólalása egy üzenet) és 10 dokumentum naponta, UTC éjfélkor újraindul.
  - Állítás: Railway → Variables → `USAGE_DAILY_TURNS` és `USAGE_DAILY_DOCUMENTS` (0 = nincs korlát), a szolgáltatás újraindul.
  - Előfeltétel: a `20261128000100_usage_daily.sql` migráció lefut a Supabase-projekten. Addig a korlát nem működik, de a kérések átmennek.
  - Ha a számláló hibázik, a kérés átmegy és naplózódik (nem zárja ki a tesztelőket).
- Valódi pénzbeli költségplafon a szolgáltatóknál (Anthropic Console, ElevenLabs, OpenAI): kézzel, a szolgáltatók felületén állítandó be havi limitként, ez a biztonsági háló. A napi korlát darabot számol, nem pénzt.
- ~~Szerver oldali kapcsoló, amivel a béta leállítható.~~ Kész (a telefonos kipróbálásra vár).
  - Bekapcsolás: Railway → a `pulse_api` szolgáltatás → Variables → `BETA_PAUSED` = `true`. A szolgáltatás újraindul, 1–2 perc múlva minden kérés 503-at kap (kivéve a `/health`), a hang is megszakad, az app pedig kiírja: „Pulse is paused for now. Please try again later.”
  - Visszakapcsolás: `BETA_PAUSED` = `false` (vagy a változó törlése), megint újraindul.
  - Korlát: a már futó hangbeszélgetés a végéig tart, csak az új kapcsolatokat állítja meg.

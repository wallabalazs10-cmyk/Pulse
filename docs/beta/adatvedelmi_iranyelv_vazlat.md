# Pulse – Adatvédelmi tájékoztató (VÁZLAT)

> **Ez vázlat, nem jogi szöveg.** A kiadás előtt jogásszal át kell nézetni. A [KITÖLTENDŐ] helyeket neked kell megadni. Amit a vázlat a rendszerről állít, azt a kód alapján kell ellenőrizni (lásd a lap alján).

## 1. Ki kezeli az adataidat
Adatkezelő: [KITÖLTENDŐ: cég/név, cím, e-mail]. Kapcsolat adatvédelmi kérdésben: [KITÖLTENDŐ].

## 2. Milyen adatot kezelünk, és miért
| Adat | Mire kell | Meddig |
|---|---|---|
| E-mail-cím, fiókazonosító | belépés, a fiókod azonosítása | a fiók törléséig |
| Beszélgetések (szöveg) | a válaszadáshoz, a korábbi beszélgetések folytatásához | a törlésig [KITÖLTENDŐ: megőrzési idő] |
| Emlékek (amit megjegyeztetsz) | hogy Pulse később is tudja, amit kértél | a törlésig |
| Dokumentumok, képek, amiket beolvastatsz | a kért kérdés megválaszolásához | [ELLENŐRIZENDŐ: a képet nem tároljuk; a kinyert szöveg tárolása?] |
| Hang | beszédfelismerés a hangparancshoz | **nem tároljuk** [ELLENŐRIZENDŐ] |
| Működési mérések (válaszidő, hibák) | a szolgáltatás javítása | csak számok, szöveg nélkül [ELLENŐRIZENDŐ: naplózási idő] |

## 3. Kik dolgozzák fel az adatot (adatfeldolgozók)
A szolgáltatás működtetéséhez külső szolgáltatókat használunk. [ELLENŐRIZENDŐ: a végleges lista és az adatfeldolgozói szerződések]
- Nyelvi modell: Anthropic (válaszok)
- Beszédfelismerés és beszédszintézis: [KITÖLTENDŐ: szolgáltató neve]
- Szöveg-beágyazás (emlékek kereséséhez): OpenAI
- Adatbázis és belépés: Supabase (régió: [KITÖLTENDŐ])
- Szerver: Railway (régió: [KITÖLTENDŐ])
Egyes szolgáltatók az EGT-n kívül (pl. USA) is feldolgozhatnak adatot. [KITÖLTENDŐ: jogalap az adattovábbításra, pl. megfelelőségi határozat vagy általános szerződési feltételek]

## 4. Jogalap
[KITÖLTENDŐ jogásszal: szerződés teljesítése a szolgáltatáshoz; hozzájárulás az opcionális funkciókhoz, pl. névjegyek, naptár, hívás, üzenet.]

## 5. A jogaid
Kérheted az adataid **kiadását** (exportját), **helyesbítését** és **törlését**. [A kiadás és törlés az alkalmazásban: ELLENŐRIZENDŐ, hogy elkészült-e a béta indulásáig.] Panaszt tehetsz a Nemzeti Adatvédelmi és Információszabadság Hatóságnál (NAIH).

## 6. Mit nem csinál Pulse a háttérben
- Nem hallgat folyamatosan; csak akkor, ha te indítod. [ELLENŐRIZENDŐ a hívószó-funkció bevezetésekor, mert ez a mondat akkor változik]
- Hívást, üzenetet, emlékeztetőt, naptárbejegyzést csak a te jóváhagyásod után hajt végre.

## 7. Gyermekek
A szolgáltatás 16 év alattiaknak nem szól. [JOGÁSSZAL EGYEZTETENDŐ]

## 8. Változások
Ha ez a tájékoztató változik, az alkalmazásban jelezzük. Utolsó módosítás: [DÁTUM].

---
**Ellenőrzés a kódban a kiadás előtt (laptoppal):** hang tárolása (`docs/voice.md` §6 szerint nincs), dokumentum-/képtárolás (az M14 szerint kép nincs, kinyert szöveg?), naplók tartalma (`SAFE_FIELDS`), melyik szolgáltató végzi a beszédfelismerést/-szintézist, adatbázis- és szerverrégió.

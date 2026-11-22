# Pulse dizájnnyelv – első vázlat (3. fázis)

Ez specifikáció, nem kód. A kliens megnézése után (laptoppal) kiderül, mi van meg belőle, és auditlistává alakul.

## 1. Alapelv
Pulse akkor jó, ha a felhasználó **mindig tudja, mit csinál éppen**: hallgat, gondolkodik, beszél, vagy vár rá. A felület nem díszít, hanem állapotot mutat.

## 2. Állapotok (a szerver `VoiceState` állapotaihoz igazítva)
| Állapot | Az Orb viselkedése | Állapotsor (HU / EN) | Hang / rezgés |
|---|---|---|---|
| Üresjárat | nyugodt, lassú „légzés" | Érintsd meg, és beszélj / Tap and speak | – |
| Hallgat | hanghoz igazodó finom hullámzás | Hallgatlak… / Listening… | rövid, halk indító hang |
| Feldolgozás | körbe forgó fény, a hullám elhal | Gondolkodom… / Thinking… | – |
| Beszél | a hang ritmusához igazodó pulzálás | (a válasz szövege látszik) | – |
| Megszakítva | az Orb azonnal elcsendesedik | Rendben, hallgatlak / Okay, I'm listening | rövid rezgés |
| Hiba | egyszeri halk „rázkódás", majd nyugalom | rövid, érthető ok és teendő | – |
| Megerősítés kell | az Orb megáll, alatta kártya | Felhívjam Annát? [Igen] [Nem] | rövid rezgés |

## 3. Mozgás
- Állapotváltás: 200–300 ms, lágy gyorsulás-lassulás; sehol nincs hirtelen ugrás.
- A megszakításra az Orb **100 ms-on belül** reagál, mert ez a legérzékenyebb pillanat.
- „Csökkentett mozgás" beállítás esetén a mozgások helyett színváltás és felirat jelzi az állapotot.

## 4. Szöveg és hang
- Rövid mondatok; magyarul tegező, nyugodt hangnem. Hibaüzenet sosem technikai („Nem értettem, megismételnéd?", nem „STT timeout").
- Mindig látható, mit értett Pulse (az átirat), mert ebből látja a felhasználó, hol csúszott el.

## 5. Bizalom a felületen
- Minden mellékhatású művelet (hívás, üzenet, emlékeztető, naptár) **előbb látható kártyán** jelenik meg, a pontos tartalommal, és csak az „Igen" után fut le.
- Lefutás után 10 másodpercig **Visszavonás** gomb ott, ahol ez lehetséges.
- Az „Napló" nézet felsorolja, mit tett Pulse és mikor (a műveleti napló nézet, 2. fázis).

## 6. Hozzáférhetőség
Minimum 48 dp érintési felület; a szöveg kontrasztja legalább 4,5:1; képernyőolvasóval minden állapotváltás bemondva; nagy betűméretnél nem tör el a felület.

## 7. Auditlista (a gépes lépés)
1. Melyik képernyőn mi van meg a fentiekből, képernyőkép készítése minden állapotról.
2. A szín-, betű- és távolságértékek egy helyen vannak-e (téma), vagy szétszórva.
3. A „Gépelés" és „Hang" közötti váltás minden képernyőről elérhető-e.
4. Üres, hiba- és offline állapotok minden fő képernyőn.
5. Az első indítás (belépés, engedélykérés) lépései: mennyi kattintás a használatig.

# Pulse Core – határok (vázlat, 7. fázis)

> A tartalom a korábbi munkából és a leírásokból összeállított **vázlat**. Minden modulnevet a kódon kell ellenőrizni (laptoppal), mielőtt végleges lesz.

## Cél
A Pulse „magja" legyen önállóan is használható és eladható: a felhasználói felülettől (Flutter-kliens) függetlenül.

## Rétegek és határaik
1. **Agy (Brain)**: bemenet a szöveg és a kontextus, kimenet események (szöveg, eszközművelet-kérés, hiba). Soha nem hajt végre mellékhatást közvetlenül; csak javasol.
2. **Modellkapu**: az egyetlen hely, ahol nyelvi modellt hívunk. Cserélhető szolgáltató; a többi réteg nem tud róla, melyik modell fut.
3. **Eszközkapu (Tool Gateway, `app/tools`) és az Agy kockázati szintjei (`app.brain.intent.RiskLevel`: LOW / MEDIUM / HIGH)**: a javasolt műveletet itt ítéljük meg (feloldás → ellenőrzés → engedély → megerősítés → végrehajtás). Az eszközön futó műveletek (jelenleg `open_app`, `call`, `send_message`) az Agyból `device_action` eseményként mennek ki; a végrehajtás mindig az eszközön, a felhasználó engedélyével történik. A két mechanizmus egységesítése (egy közös művelet-táblázat) a 5. fázis feladata.
4. **Engedélyek és napló**: ki, mikor, mit engedélyezett; mit tett a rendszer. Ez a bizalmi réteg, és maga is érték.
5. **Memória és kontextus**: emlékek, összefoglalók, dokumentumok; ide kerül később a képernyő-kontextus is.
6. **Hang**: beszédfelismerés és -szintézis szolgáltatói illesztőkkel; a hang nem tárolódik.

## Szabályok a határokra
- Réteg csak a nála alacsonyabb réteg nyilvános felületét hívja.
- Nincs titok (kulcs) a kódban; minden szolgáltató illesztőn keresztül.
- Minden réteg tesztelhető szolgáltató nélkül (hamis illesztővel).

## API-felület terve (SDK még nem)
- `respond(text, context) -> események`
- `propose_action(...) -> döntés` (a katalógus alapján)
- `remember / recall`
- `transcribe / speak` (hang)

## Ami a licencelhetőséghez kell (később)
Dokumentáció, példa-integráció, a kliensfüggetlen tesztkészlet (a mérési és értékelő rendszer ennek része), tiszta függőséglista.

## Teendő laptoppal
Modul-térkép készítése a tényleges `app/` mappából, és eltérések bejegyzése ide.

# Google Play zárt béta – teendők

Sorrend szerint. A ✋ jelű lépéseket neked kell megcsinálnod (fiók, fizetés, jogi nyilatkozat); ezeket nem végzem el helyetted.

1. ✋ **Fejlesztői fiók** létrehozása a Play Console-on (egyszeri regisztrációs díj; személyes vagy szervezeti fiók – a szervezeti más ellenőrzést kér).
2. **Védjegy-ellenőrzés a „Pulse” névre** a kiadás előtt (EUIPO / magyar SZTNH adatbázis, Play Store névütközés). Ez a legolcsóbb időszak a névváltásra. A „Pulse” nagyon gyakori név, ezért ez valós kockázat.
3. **Csomagnév és aláírás**: végleges csomagnév (nem változtatható később), feltöltési kulcs biztonságos őrzése (a kulcsot sosem a repóba).
4. **Kiadási build**: `flutter build appbundle --release` (a Play AAB-t kér, nem APK-t) a produkciós beállításokkal, nem a staging-gel.
5. **Adatvédelmi tájékoztató** közzététele nyilvános URL-en (lásd `adatvedelmi_iranyelv_vazlat.md`); az URL kell a Play-ben.
6. **Adatbiztonsági űrlap** (Data safety) kitöltése: milyen adat, kinek megy tovább, titkosított-e, törölhető-e.
7. **Tartalmi besorolás** és célközönség kitöltése.
8. **Engedélyek indoklása**: a mikrofon, névjegyek, telefon, értesítések, „asszisztens” szerep használatát a Play külön kérdezheti; minden engedélynek írott indoklása legyen.
9. **Zárt tesztsáv** létrehozása, a tesztelők e-mail-listája vagy Google-csoport. ✋ (Megjegyzés: új személyes fiókoknál a Play előírhat minimális tesztelői létszámot és időtartamot a produkcióba lépéshez; a pontos feltételt a kiadáskor a Console mutatja, azt ellenőrizd.)
10. **Visszajelzés-gyűjtés**: egy rövid űrlap (lásd `beta_utmutato.md`) és egy hibabejelentési csatorna.
11. **Hibajelentés**: összeomlás-gyűjtés (Play Console vitals vagy külső eszköz) bekapcsolása, és az előtte átnézett adatvédelmi hatás.
12. **Visszavonási terv**: ha valami súlyos hiba derül ki, hogyan állítod le a tesztet (sáv leállítása, szerver oldali kapcsoló).

## Amit a kódban még meg kell csinálni a béta előtt (laptoppal)
- Éles hitelesítés (a mostani teszthitelesítés helyett).
- Adatexport és -törlés a felhasználónak.
- Használati korlátok és költségkorlát felhasználónként (a dokumentumfeltöltés korlátját még nem ellenőriztük).
- Szerver oldali kapcsoló, amivel a béta leállítható.

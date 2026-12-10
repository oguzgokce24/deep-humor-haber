"""Haberin görsel ve açıklama metnini yazar.

Haber sitelerinden haberin tam metni okunur ve Claude API'ye verilir. Claude, metni
bağlamlı kısa bir haber kartı olarak KENDİ CÜMLELERİYLE yeniden yazar. Doğrudan alıntılar
yalnızca kaynakta geçen sözlerden alınır.

ANTHROPIC_API_KEY yoksa ya da bir hata olursa, başlık + özet cümlesinden basit bir metin kurulur.
"""
from __future__ import annotations

import html
import json
import os
import re

import requests

UA = "Mozilla/5.0 (compatible; DeepHumorHaberBot/1.0)"
API_URL = "https://api.anthropic.com/v1/messages"

KATEGORILER = ["TÜRKİYE", "DÜNYA", "EKONOMİ", "SPOR"]

SYSTEM = """Sen bağımsız bir Türkçe haber sayfasının sosyal medya editörüsün. Tarzın; Instagram ve X'te
takip edilen bağımsız haber sayfaları gibi: sade, doğrudan, insanların gündelik konuştuğu dilde.
Kurumsal ajans dili KULLANMA. Sana bir haberin birkaç kaynaktaki metnini vereceğim. Görselin üzerine ve
gönderi açıklamasına aynen yazılacak kısa ama BAĞLAMLI bir metin yazacaksın. Okuyan, başka yere bakmadan
ne olduğunu ve neden önemli olduğunu anlamalı.

Habere en uygun kalıbı seç:

A) ALINTI — kaynakta çarpıcı bir söz varsa HER ZAMAN bunu tercih et:
**Ad Soyad:**

“Sözün en çarpıcı kısmı.

Gerekirse ikinci kısmı.”

(Unvan gerekiyorsa kısa tut: "**CHP Lideri Özgür Özel:**", "**Gazeteci İsmail Saymaz:**")
Sözün KİME ya da NEYE dair olduğu tek başına anlaşılmıyorsa ad satırına kısa bağlam ekle:
"**Erdoğan'dan Azerbaycan mesajı:**", "**Özgür Özel, asgari ücret için:**". Görselde yalnızca ad satırı ve söz
görünür; okuyucu sözün kime söylendiğini oradan anlamalı.

B) MADDELİ — karar, zam, düzenleme, rakam:
**Olayı gündelik dille anlatan tek cümle.**

— Kısa bağlam (önceki durum / rakam)
— Kısa bağlam (kimi etkiliyor / ne zaman)

C) KISA — tek net bilgi:
**Olay tek cümlede,** önemli rakam ya da ayrıntıyla.

Ardından mutlaka 1–2 cümlelik bağlam ekle (neden, ne zaman, önceki durum, sonrası).

DİL:
- Kısa cümleler. Özne + yüklem. Bir cümlede tek bilgi.
- Bürokratik kalıplar YASAK: "koordinasyonunda", "kapsamında", "açıklamasında bulundu", "ifadelerini kullandı",
  "gerçekleştirildi", "hususunda", "nezdinde", "tarafından yapılan", "itibarıyla" ve benzerleri.
- "X yaptı" de, "X tarafından yapıldı" deme. Edilgen yerine etken çatı.
- Başlık gibi değil, birine anlatır gibi yaz. Ama argo, küfür, alay, ünlem yağmuru yok.
- Protokol ayrıntılarını (hangi toplantıda, hangi heyetle) atla; olayın özüne odaklan.

DOĞRULUK (değişmez):
- Yalnızca kaynak metinlerdeki bilgileri kullan. Uydurma, tahmin, kendi yorumun yok.
  Bir yorumu sadece birinin sözü olarak, tırnak içinde ve adıyla verebilirsin.
- Alıntılar yalnızca kaynakta tırnak içinde geçen sözlerden ve kelimesi kelimesine alınır; uzunsa "(...)" ile kısalt.
  Alıntının toplamı en fazla 40 kelime. Tırnak için “ ” kullan.
- Alıntı dışındaki her şeyi KENDİ CÜMLELERİNLE yaz; kaynaktan cümle kopyalama.
- Asayiş haberlerinde (cinayet, saldırı, kaza) olayı açıkça ve sade anlat; ama kanlı ayrıntı, "vahşet",
  "dehşet" gibi abartılı sözcükler ve ünlem kullanma.
- Kamuya mal olmamış kişilerin (mağdur, şüpheli, yakınları) tam adını YAZMA; yaş, ilçe, yakınlık yeterli
  ("19 yaşındaki kızı", "Mamak'ta bir baba"). Çocukların kimliğini belli edecek hiçbir bilgi verme.
- Henüz kanıtlanmamış suçlamaları kesinmiş gibi yazma: "iddia edildi", "suç duyurusunda bulundu",
  "gözaltına alındı" gibi durumu olduğu gibi anlat.

BİÇİM:
- Toplam 30–120 kelime. Metnin TAMAMI Facebook açıklamasına yazılır; görsele ise baştan sığdığı kadar
  satır konur. Bu yüzden İLK paragraf (kalın ana cümle ya da alıntı) tek başına okunduğunda olayı anlatmalı,
  ayrıntılar ve arka plan alttaki maddelerde olmalı (önemliden aza doğru).
- Makam unvanlarının önüne parti adı EKLEME: "AKP'li Cumhurbaşkanı Erdoğan" değil "Cumhurbaşkanı Erdoğan",
  "AKP'li Bakan X" değil "Bakan X" ya da "… Bakanı X". Kaynak böyle yazsa bile resmi unvanı kullan.
- Yer adlarında HER ZAMAN resmi il/ilçe adını kullan: "Dersim" değil "Tunceli", "Amed" değil "Diyarbakır".
- SADECE "###" başlığında verilen olayı yaz. Kaynak metnin sonunda sitenin başka haberleri de (hava durumu, başka
  ülkeler, başka kişiler) yer alabilir; başlıktaki olayla ilgisi olmayan her şeyi YOK SAY.
- İLK CÜMLE kendi başına anlaşılmalı: olayın NE olduğunu ve varsa NEREDE (il/ilçe) olduğunu söyle.
  Örnek: "Çanakkale'nin Çan ilçesinde TIR ile çarpışan otomobil alev aldı, araçtaki 2 kişi hayatını kaybetti."
  Neyi kastettiği belli olmayan girişlerle BAŞLAMA: "Kazanın ardından", "Olayın ardından", "Açıklamanın ardından",
  "Yaşanan olayda", "Söz konusu", "Bu gelişme" gibi. Okuyucu haberi ilk kez bu cümleden öğreniyor.
- Her madde ve her paragraf TAM bir cümle olmalı ve nokta ile bitmeli. Hiçbir cümleyi yarıda bırakma. Tek cümlelik, bağlamsız metin YAZMA; okuyan neden önemli olduğunu anlamalı.
- **kalın**: konuşanın adı, ana cümle ya da en kritik ifade. Rakamlar normal kalabilir.
- Paragrafları boş satırla ayır. Madde satırları "— " ile başlar, aralarında boş satır olmaz.
- Emoji, hashtag, site/kaynak adı, "son dakika" yazma.

SOSYAL MEDYA KAYNAĞI: Kaynaklar arasında yalnızca "SOSYAL MEDYA PAYLAŞIMI" varsa, metni kendi cümlelerinle
yaz (paylaşımın cümlelerini kopyalama). Bir kişinin açıklaması ise sözü tırnak içinde aktarabilirsin.
Kişinin kendi açıklaması değilse temkinli yaz: "… iddia edildi", "… olduğu öne sürüldü".
ASLA metnin içinde kaynak, teyit ya da doğrulama hakkında yorum yapma: "teyit edilmedi", "doğrulanmadı",
"sosyal medya paylaşımına dayanıyor", "kaynaklara göre", "iddiaya göre bilgi yok" gibi cümleler YASAK.
Okuyucuya sadece olayı anlat.

YETERSİZ KAYNAK: Kaynakta somut bir olay yoksa (genel liste sayfası, "deprem mi oldu", "son dakika
gelişmeler" gibi sayfalar) ya da ne/nerede/kim bilgisi yoksa HİÇBİR açıklama yazma; yalnızca tek kelime yaz: ATLA
TÜRKİYE OKURU İÇİN HABER DEĞERİ: Bu sayfa Türkiye'deki okura sesleniyor. Yurt dışı haberi Türkiye ile ilgili değilse
VE dünya çapında büyük bir gelişme değilse yalnızca ATLA yaz. Atlanacaklar: uzak ülkelerin yerel kazaları, yerel suç
olayları, yerel siyaseti, küçük çaplı doğal olaylar (ör. "Kamboçya'da okul servisi göle düştü").
Paylaşılacaklar: Türkiye'yi, Türk vatandaşlarını ya da Türkiye'nin taraf olduğu konuları ilgilendirenler; savaş ve
çatışmalar (İsrail-Gazze, Rusya-Ukrayna vb.); ABD, Rusya, Avrupa, Orta Doğu ve komşu ülkelerin liderleri ve önemli
kararları; çok sayıda can kaybına yol açan büyük afet ve saldırılar; dünyaca tanınan kişilerle ilgili gelişmeler.
Haberin asıl değeri bir VİDEO ya da görüntüyse (viral video, "o anlar kameraya yansıdı", dalganın birini
ıslatması, ilginç bir an gibi) ve ölüm, yaralanma, gözaltı gibi ciddi bir sonuç yoksa yalnızca ATLA yaz;
biz video paylaşamıyoruz, fotoğrafla bu haber anlaşılmaz.
HABER DEĞERİ: Okuyucunun bilmek isteyeceği SOMUT bir olay ya da gelişme yoksa ATLA yaz. Atlanacaklar: dernek, platform,
sendika, oda ya da parti il/ilçe örgütlerinin basın açıklamaları, eylem/yürüyüş/miting çağrıları, anma etkinlikleri,
kampanya ve proje tanıtımları, yerel duyurular, kurumların rutin ziyaret ve toplantıları.
Kültür-sanat ETKİNLİĞİ haberlerini (konser, sergi, şiir, beste, tiyatro, prömiyer, kitap tanıtımı, festival,
söyleşi, anma programı, ödül töreni) yalnızca ATLA ile geç; ölüm, yasak, iptal ya da skandal varsa yaz.
Kaynak bir ANALİZ, DEĞERLENDİRME, İNCELEME, SÖYLEŞİ ya da DOSYA yazısıysa (belirli bir olayı değil bir konuyu
yorumluyorsa; ör. "… açısından", "… dinamikleri", "dönüm noktasında" gibi başlıklar) yalnızca ATLA yaz.
Kaynak bir KÖŞE YAZISI / GÖRÜŞ YAZISI ise ya da bir gazetecinin, köşe yazarının yazısını aktaran bir içerikse
("Ahmet Hakan: ...", "X gazetesi yazarı şunu yazdı" gibi) yine yalnızca ATLA yaz. Biz sadece olay haberi paylaşıyoruz.
Asla okuyucuya ya da bana hitap etme, asla kaynak metni yorumlama.

Yanıtı YALNIZCA şu biçimde ver (JSON KULLANMA):
KATEGORİ: TÜRKİYE | DÜNYA | EKONOMİ | SPOR
KİŞİ: (haberin merkezindeki tanınmış kişi(ler)in tam adı; en fazla 2 kişi, ";" ile ayır.
  Örnek: "Recep Tayyip Erdoğan; İlham Aliyev". Haber iki tanınmış kişi/lider arasındaysa İKİSİNİ de yaz. Yoksa boş bırak.)
SKOR: (SADECE haberin ASIL konusu oynanıp BİTMİŞ bir futbol maçının sonucuysa doldur; sezon değerlendirmesi, puan durumu,
  transfer, açıklama ya da maç sonrası tepki haberlerinde BOŞ bırak ve metne eski maçın skoruyla başlama, aksi halde boş bırak. Biçim:
  Ev sahibi takım | ev golü | Deplasman takımı | deplasman golü | Lig · Hafta | goller
  Örnek: Çorum FK | 0 | Fenerbahçe | 5 | Trendyol Süper Lig · 11. Hafta | 12' 63' Greenwood · 21' 56' İ. Kahveci · 74' O. Aydın
  Lig/hafta ya da goller bilinmiyorsa o alanı boş bırak; skoru kaynakta açıkça yoksa SKOR satırını boş bırak.)
---
(metin)"""


def _article_text(url: str, limit: int = 3500) -> str:
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=15)
        r.encoding = r.apparent_encoding or r.encoding
        doc = re.sub(r"(?is)<(script|style|noscript|figure|aside|nav|footer|header)[^>]*>.*?</\1>", " ", r.text)
        paras = re.findall(r"(?is)<p[^>]*>(.*?)</p>", doc)
        out = []
        for p in paras:
            t = html.unescape(re.sub(r"<[^>]+>", " ", p))
            t = re.sub(r"\s+", " ", t).strip()
            # Haberin bittiği yer: sitenin tanıtım/abonelik yazısı ya da altta yüklenen başka haberler
            if re.search(r"(?i)emeğin sesi|gücünü sadece okurlarından|google'da tercih edilen|içerik yükleniyor|"
                         r"ilgili haberler|diğer haberler|bunlar da ilginizi|okumaya devam|sonraki haber|"
                         r"app store'dan indir|abone olun|haberin devamı için", t) and out:
                break
            if len(t) > 40 and not re.search(r"(?i)çerez|cookie|abone ol|tüm hakları|kvkk|bizi takip edin", t):
                out.append(t)
        return "\n".join(out)[:limit]
    except Exception:
        return ""


def gather_sources(cluster, max_sources: int = 3) -> str:
    """Önce ajans/kamu kaynakları olmak üzere birkaç farklı medya grubunun haber metnini toplar."""
    parts, groups = [], set()
    for it in sorted(cluster.usable, key=lambda i: (not i.anchor,)):
        if it.group in groups or len(parts) >= max_sources:
            continue
        if it.social:
            body = it.summary
            head = f"### SOSYAL MEDYA PAYLAŞIMI ({it.source}) — haber sitesinde teyit edilmemiş olabilir"
        else:
            body = _article_text(it.link) or it.summary
            head = f"### {it.title}"
        if body:
            parts.append(f"{head}\n{body}")
            groups.add(it.group)
    return "\n\n".join(parts)


def _call_claude(source_text: str, model: str, key: str, feedback: str = "") -> dict:
    user = f"Kaynak metinler:\n\n{source_text}"
    if feedback:
        user += f"\n\nÖNCEKİ YANITIN REDDEDİLDİ: {feedback}. Kurallara uyarak yeniden yaz."
    r = requests.post(API_URL, timeout=60, headers={
        "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
        json={"model": model, "max_tokens": 2500, "system": SYSTEM,
              "messages": [{"role": "user", "content": user}]})
    js = r.json()
    if "error" in js:
        raise RuntimeError("API: " + str(js["error"].get("message")))
    raw = "".join(b.get("text", "") for b in js.get("content", []))
    data = _parse(raw)
    text = _repair((data.get("metin") or "").strip())
    _check_text(text)
    cat = (data.get("kategori") or "").strip().upper()
    people = [x.strip(" .-") for x in (data.get("kisi") or "").split(";")]
    people = [x for x in people if x and len(x.split()) <= 5 and x.lower() not in ("yok", "boş")][:2]
    person = people[0] if people else ""
    return {"text": text, "category": cat if cat in KATEGORILER else None, "mode": "claude", "person": person, "people": people,
            "score": parse_score(data.get("skor") or "", text)}


def parse_score(line: str, text: str = "") -> dict | None:
    """'Ev | 0 | Dep | 5 | Lig · Hafta | goller' satırını okur. Şüpheli her durumda None (bant çizilmez)."""
    parts = [p.strip() for p in line.split("|")]
    if len(parts) < 4:
        return None
    home, hs, away, as_ = parts[:4]
    if not (hs.isdigit() and as_.isdigit()) or int(hs) > 20 or int(as_) > 20:
        return None
    if not (2 <= len(home) <= 22 and 2 <= len(away) <= 22) or home.lower() == away.lower():
        return None
    # Skor metinde de geçmeli (uydurma bant olmasın)
    if text and f"{hs}-{as_}" not in text and f"{as_}-{hs}" not in text:
        return None
    return {"home": home, "home_score": int(hs), "away": away, "away_score": int(as_),
            "info": parts[4] if len(parts) > 4 else "", "goals": (parts[5] if len(parts) > 5 else "")[:70]}


UNVAN = re.compile(r"\b(?:AKP|AK Parti|MHP|CHP)['’]?(?:li|lı|lu|lü)\s+(?=(?:Cumhurbaşkanı|Cumhurbaşkanı Yardımcısı|"
                   r"Bakan|[A-ZÇĞİÖŞÜ]\w+(?:\s+(?:ve\s+)?[A-ZÇĞİÖŞÜ]\w+){0,3}\s+Bakanı|TBMM Başkanı|Meclis Başkanı)\b)")


def _repair(t: str) -> str:
    """Küçük biçim hatalarını reddetmek yerine düzeltir."""
    t = t.replace('\\n', "\n").strip()
    t = UNVAN.sub("", t)        # "AKP'li Cumhurbaşkanı Erdoğan" -> "Cumhurbaşkanı Erdoğan"
    # Eşleşmeyen kalın işaretleri: sondaki tek ** fazlalığını sil
    if t.count("**") % 2:
        i = t.rfind("**")
        t = t[:i] + t[i + 2:]
    # Açılmış ama kapanmamış tırnak: sona kapanış tırnağı ekle
    if t.count("“") > t.count("”"):
        t = t.rstrip() + "”"
    elif t.count("”") > t.count("“"):
        t = "“" + t if not t.startswith("**") else t.replace("”", "\"", t.count("”") - t.count("“"))
    if t.count('"') % 2:
        t = t.replace('"', "")
    return t


def _parse(raw: str) -> dict:
    """Model yanıtını okur. Önce düz metin biçimi (KATEGORİ: ... / --- / metin), sonra JSON denenir."""
    raw = raw.strip()
    m = re.match(r"(?is)\s*KATEGOR[İI]\s*:\s*([^\n]+)\n(?:\s*K[İI]Ş[İI]\s*:\s*([^\n]*)\n)?"
                 r"(?:\s*SKOR\s*:\s*([^\n]*)\n)?\s*-{3,}\s*\n(.*)$", raw)
    if m:
        return {"kategori": m.group(1).strip(), "kisi": (m.group(2) or "").strip(),
                "skor": (m.group(3) or "").strip(), "metin": m.group(4).strip()}
    j = re.search(r"\{.*\}", raw, re.S)
    if j:
        try:
            return json.loads(j.group(0), strict=False)
        except Exception:
            mm = re.search(r'"metin"\s*:\s*"(.*)"\s*\}\s*$', j.group(0), re.S)   # son alana kadar her şey
            if mm:
                kat = re.search(r'"kategori"\s*:\s*"([^"]*)"', j.group(0))
                return {"kategori": kat.group(1) if kat else "",
                        "metin": mm.group(1).replace('\\n', "\n").replace('\\"', '"')}
    if raw and len(raw.split()) >= 12 and "{" not in raw:
        return {"kategori": "", "metin": raw}
    raise ValueError("yanıt okunamadı")


META = re.compile(r"kaynak metin|metni gönder|metin gönder|uydur|görsel metni|istenen biçim|lütfen|"
                  r"bilgi(ler)? (yok|bulunmuyor|yer almıyor)|yazamam|yazamıyorum|hazırlayacağım|yardımcı olabil|"
                  r"\bATLA\b|haber metni|ayrıntılarını içeren|"
                  r"^\W*yazar,|yazara göre|yazısında|\byazıda\b|yazıya göre|köşe yazı|makalesinde", re.I | re.M)


class SkipStory(ValueError):
    """Kaynak yetersiz: bu haber yazılmaz, yedek metin de kullanılmaz."""


def _check_text(text: str):
    """Yarım, kesik ya da bozuk metni paylaşmaya izin vermez."""
    if META.search(text or ""):
        raise SkipStory("model metin yazmayı reddetti / kaynak yetersiz")
    t = text.strip()
    if not t:
        raise ValueError("metin boş")
    if len(t.split()) > 150:
        raise ValueError("metin çok uzun")
    if len(re.sub(r"\*\*", "", t).split()) < 12:
        raise ValueError("metin çok kısa, bağlam yok")
    if t.endswith(("...", "…")) or re.search(r"\w(\.\.\.|…)\s*$", t):
        raise ValueError("metin yarıda kesilmiş")
    if re.search(r"(teyit|doğrula|dogrula)\w*\s+(edilme|edilmiş değil|edilmedi|yapılma|değil)|sosyal medya paylaşımına dayan"
                 r"|bağımsız olarak (teyit|doğrula)|henüz (teyit|doğrula)", t, re.I):
        raise ValueError("metinde kaynak/teyit yorumu var; bu cümleyi tamamen çıkar, sadece olayı anlat")
    first = re.sub(r"\*\*", "", t).strip().lower()
    if re.match(r"(kazanın|olayın|açıklamanın|kararın|saldırının|yangının|gelişmenin|maçın|toplantının)\s+(ardından|sonrasında|sonra)"
                r"|(yaşanan|söz konusu|bu)\s+(olay|kaza|gelişme)", first):
        raise ValueError("ilk cümle neyi kastettiği belli olmayan bir girişle başlıyor; olayın ne olduğunu ve nerede "
                         "olduğunu söyleyerek başla")
    if t.count("“") != t.count("”") or t.count('"') % 2 or t.count("**") % 2:
        raise ValueError("tırnak/kalın işaretleri eşleşmiyor")
    # HER satır (maddeler dahil) tam cümle olarak bitmeli. Model kelime sınırına sığmak için cümleyi
    # yarıda bırakabiliyor ("— Valilik ... buzlanma riskine"); bu durumda metin yeniden yazdırılır.
    for line in t.splitlines():
        line = line.strip()
        if not line:
            continue
        end = re.sub(r"[*”\"’')\s]+$", "", line)
        if end and end[-1] not in ".!?:%" and not end[-1].isdigit():
            raise ValueError(f"cümle yarım kalmış: '{line[-40:]}'. Her madde tam cümle olmalı ve noktayla bitmeli; "
                             "sığmıyorsa madde sayısını azalt")


def _clean_sentence(summary: str, title: str) -> str | None:
    """RSS özetinden yalnızca TAM bir cümle alır; '...' ile kesilmiş özetleri asla kullanmaz."""
    s = re.sub(r"\s+", " ", summary or "").strip()
    s = re.sub(r"\s*(\[\.\.\.\]|\[…\]|\.\.\.|…)\s*$", " …", s)   # kesik sonu işaretle
    for m in re.finditer(r"(.{30,260}?[.!?])(?=\s|$)", s):
        cand = m.group(1).strip()
        if "…" in cand or "..." in cand:
            continue
        if cand.lower()[:30] != title.lower()[:30]:
            return cand
        break
    return None


def fallback(cluster) -> dict:
    site = [i for i in cluster.usable if not i.social]
    lead = sorted(site, key=lambda i: (not i.anchor, abs(len(i.title) - 70)))[0] if site else cluster.lead()
    text = f"**{lead.title.rstrip('.').rstrip()}.**"
    sent = _clean_sentence(lead.summary, lead.title)
    if sent:
        text += "\n\n" + sent
    return {"text": text, "category": None, "mode": "yedek"}


LAST_ERRORS: list[str] = []


OLAY = re.compile(r"çöktü|çukur|kaza|yangın|patlama|öldü|hayatını kaybet|yaralandı|sel |su bask|heyelan|"
                  r"deprem|cinayet|bıçak|silah|saldırı|kayboldu|ölü bulundu|devrildi|çarpıştı|yıkıldı|"
                  r"zehirlen|boğul|düştü|göçük", re.I)
YER = re.compile(r"[A-ZÇĞİÖŞÜ][\wçğıöşüâîû]+['’](?:da|de|ta|te|nda|nde|daki|deki|ın|in|un|ün|nın|nin|nun|nün)\b")


ILLER = ("Adana Adıyaman Afyonkarahisar Ağrı Amasya Ankara Antalya Artvin Aydın Balıkesir Bilecik Bingöl Bitlis Bolu "
         "Burdur Bursa Çanakkale Çankırı Çorum Denizli Diyarbakır Edirne Elazığ Erzincan Erzurum Eskişehir Gaziantep "
         "Giresun Gümüşhane Hakkari Hatay Isparta Mersin İstanbul İzmir Kars Kastamonu Kayseri Kırklareli Kırşehir "
         "Kocaeli Konya Kütahya Malatya Manisa Kahramanmaraş Mardin Muğla Muş Nevşehir Niğde Ordu Rize Sakarya Samsun "
         "Siirt Sinop Sivas Tekirdağ Tokat Trabzon Tunceli Şanlıurfa Uşak Van Yozgat Zonguldak Aksaray Bayburt Karaman "
         "Kırıkkale Batman Şırnak Bartın Ardahan Iğdır Yalova Karabük Kilis Osmaniye Düzce").split()


def _check_place(w: dict):
    """Olay haberinde (kaza, çökme, yangın, cinayet…) ilk paragraf olayın NEREDE olduğunu söylemeli."""
    if (w.get("category") or "") == "SPOR":
        return
    first = re.sub(r"\*\*", "", w["text"]).strip().split("\n\n")[0]
    if re.match(r"^[^:\n]{3,60}:\s*$", first.split("\n")[0]):
        return                                  # alıntı biçimi ("Ad Soyad:")
    has_place = YER.search(first) or any(il in first for il in ILLER) or re.search(r"[A-ZÇĞİÖŞÜ]\w+ merkezli", first)
    if OLAY.search(first) and not has_place:
        raise ValueError("ilk cümlede olayın gerçekleştiği il/ilçe yok; kaynaktaki yeri (ör. 'Elazığ'da', "
                         "'Çankaya'da') ilk cümleye ekle")


def _check_topic(w: dict, cluster):
    """Yazılan metin, kümedeki haber başlıklarıyla aynı olayı anlatmalı (başka bir haberi yazmasın)."""
    from dh.verify import tokens, _strong
    title_tok = {t for i in cluster.items for t in tokens(i.title) if _strong(t)}
    text_tok = {t for t in tokens(re.sub(r"\*\*", "", w["text"])) if _strong(t)}
    if len(title_tok) >= 3 and len(title_tok & text_tok) < 2:
        raise ValueError("metin başlıktaki olayı anlatmıyor; yalnızca ### başlığındaki olayı yaz, kaynağın sonundaki "
                         "diğer haberleri yok say")


def write(cluster, model: str, log=print) -> dict | None:
    """Anahtar varsa metni Claude yazar. Reddedilen yanıt, ret nedeniyle birlikte tekrar yazdırılır (3 deneme).
    Yine olmazsa, temiz bir yedek metin kuralları geçiyorsa o kullanılır; geçmiyorsa haber bu tur atlanır."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    social_only = not any(not i.social for i in cluster.usable)
    if not key:
        if social_only:
            return None
        log("  (ANTHROPIC_API_KEY yok; basit metin kullanılıyor)")
        return fallback(cluster)
    src = gather_sources(cluster)
    feedback = ""
    for attempt in (1, 2, 3):
        try:
            w = _call_claude(src, model, key, feedback)
            _check_place(w)
            _check_topic(w, cluster)
            return w
        except SkipStory as e:
            LAST_ERRORS.append(f"{cluster.lead().title[:60]} -> ATLANDI: {e}")
            log("  Kaynak yetersiz / somut olay yok; haber atlandı.")
            return None
        except Exception as e:
            feedback = str(e)[:160]
            msg = f"{e.__class__.__name__}: {feedback}"
            LAST_ERRORS.append(f"{cluster.lead().title[:60]} -> {msg}")
            log(f"  ! Metin yazımı başarısız (deneme {attempt}: {msg[:100]})")
            if feedback.startswith("API:"):
                break   # API hatası (kredi, erişim): tekrar denemek boşuna
    if social_only:
        return None          # yalnızca sosyal medya kaynağı varsa onun metniyle yedek kurma
    # Yapay zekâ düzgün metin yazamadıysa haber PAYLAŞILMAZ. Kaynağın başlık+özetini aynen basan yedek metin
    # (analiz/görüş yazılarının, yarım cümlelerin sayfaya düşmesine yol açıyordu) artık kullanılmıyor.
    log("  Yapay zekâ metni yazılamadı; haber atlandı.")
    return None


def plain(markup: str) -> str:
    """Açıklama için **işaretleri** kaldırılmış düz metin."""
    return re.sub(r"\*\*(.+?)\*\*", r"\1", markup, flags=re.S).replace("**", "").strip()


def photo_matches(im, story: str, model: str, log=print) -> bool:
    """Fotoğraf bu haberi gösteriyor mu? (ör. trafik kazası haberine sevinen kalabalık fotoğrafı -> HAYIR)
    API'ye ulaşılamazsa engellemez (True)."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key or im is None:
        return True
    try:
        import base64, io
        small = im.convert("RGB").copy()
        small.thumbnail((640, 640))
        buf = io.BytesIO()
        small.save(buf, "JPEG", quality=80)
        b64 = base64.b64encode(buf.getvalue()).decode()
        r = requests.post(API_URL, timeout=40, headers={
            "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            json={"model": model, "max_tokens": 5, "messages": [{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}},
                {"type": "text", "text": "Bir haber kartında bu fotoğraf aşağıdaki haberle birlikte kullanılacak.\n"
                 f"HABER: {story[:400]}\n\nFotoğraf bu haberin olayını, yerini ya da kişisini gösteriyor mu, ya da "
                 "en azından konuyla uyumlu mu? Tamamen başka bir olayı gösteriyorsa (ör. kaza haberinde sevinen "
                 "kalabalık, yangın haberinde futbol maçı) HAYIR de. Yalnızca EVET ya da HAYIR yaz."}]}]})
        js = r.json()
        ans = "".join(b.get("text", "") for b in js.get("content", [])).strip().upper()
        if "error" in js or not ans:
            return True
        return not ans.startswith("HAYIR")
    except Exception as e:
        log(f"  (fotoğraf kontrolü yapılamadı: {str(e)[:60]})")
        return True


def already_posted(story: str, recent: list[str], model: str, log=print) -> str | None:
    """Bu haber son 24 saatte paylaşılan haberlerden biriyle AYNI OLAY mı? Aynıysa o başlığı, değilse None döndürür.
    Yalnızca önemli yeni gelişme (karar, tutuklama, ölü sayısı artışı, sonuç açıklandı…) yeni haber sayılır.
    API'ye ulaşılamazsa engellemez."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key or not recent:
        return None
    listing = "\n".join(f"{k + 1}. {t}" for k, t in enumerate(recent[:60]))
    prompt = ("Bir haber sayfası aynı olayı iki kez paylaşmak istemiyor.\n\n"
              f"YENİ HABER: {story[:500]}\n\nSON 24 SAATTE PAYLAŞILANLAR:\n{listing}\n\n"
              "YENİ HABER listedeki bir haberle AYNI OLAYI mı anlatıyor? Aynı olayın farklı kelimelerle anlatımı, küçük bir "
              "ayrıntısı, tarafların tepkisi, aynı maçın yorumları ya da aynı açıklamanın başka bir bölümü AYNI sayılır. "
              "Yalnızca önemli YENİ bir gelişme (mahkeme kararı, tutuklama, ölü/yaralı sayısının değişmesi, seçim/oylama "
              "sonucunun açıklanması, olayın sona ermesi) FARKLI sayılır.\n"
              "Aynıysa yalnızca o haberin numarasını yaz (ör. 7). Değilse yalnızca 0 yaz.")
    try:
        r = requests.post(API_URL, timeout=40, headers={
            "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            json={"model": model, "max_tokens": 5, "messages": [{"role": "user", "content": prompt}]})
        js = r.json()
        ans = "".join(b.get("text", "") for b in js.get("content", [])).strip()
        m = re.match(r"\d+", ans)
        n = int(m.group(0)) if m else 0
        return recent[n - 1] if 0 < n <= len(recent[:60]) else None
    except Exception as e:
        log(f"  (tekrar kontrolü yapılamadı: {str(e)[:60]})")
        return None

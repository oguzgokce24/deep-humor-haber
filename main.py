"""Deep Humor Haber otomasyonu.

Her çalıştırmada:
  1) Haber kaynaklarını tarar, çok kaynaklı doğrulanan yeni haberi bulur
  2) Görselini hazırlar ve doğrudan Facebook sayfasında paylaşır

Kullanım:
  python main.py            # normal çalışma (GitHub Actions)
  python main.py --dry-run  # Facebook'a göndermeden dene; görseller out/ klasörüne
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

import yaml

from dh.collect import fetch_all, og_image
from dh.render import render_card, pick_photo
from dh import writer
from dh.xsource import fetch_x
from dh.render import wikimedia_photo, people_collage
from dh.verify import cluster, verified, similarity, story_tokens, is_duplicate_title
from dh.verify import tokens as vtokens, _strong as vstrong
from dh.channels import FacebookPage

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "state" / "state.json"
OUT = ROOT / "out"
TR = timezone(timedelta(hours=3))

KATEGORI = {
    "EKONOMİ": ["faiz", "dolar", "enflas", "borsa", "merkez banka", "asgari ücret", "euro", "altın", "zam"],
    "SPOR": ["galatasaray", "fenerbahçe", "beşiktaş", "trabzonspor", "milli takım", "maç", "gol", "transfer"],
    "DÜNYA": ["abd", "rusya", "ukrayna", "israil", "gazze", "iran", "avrupa", "nato", "bm "],
    "DEPREM": ["deprem", "afad", "büyüklüğünde"],
}


def log(*a):
    print(*a, flush=True)


def load_state():
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {"seen": [], "posted": []}


def save_state(st):
    now = datetime.now(timezone.utc)
    st["seen"] = [s for s in st["seen"] if now - datetime.fromisoformat(s["at"]) < timedelta(hours=36)]
    st["posted"] = st["posted"][-200:]
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")


def label_for(c) -> str:
    low = " " + c.lead().title.lower() + " "
    # Görseldeki dikey şeritte yazan etiket (ör. TÜRKİYE, DÜNYA, EKONOMİ, SPOR)
    for k, words in KATEGORI.items():
        if any(w in low for w in words):
            return "TÜRKİYE" if k == "DEPREM" else k
    return "TÜRKİYE"


def first_sentence(s: str, limit=260) -> str:
    s = re.sub(r"\s+", " ", s or "").strip()
    m = re.match(r"(.{40,%d}?[.!?])(\s|$)" % limit, s)
    return (m.group(1) if m else s[:limit]).strip()


def build_caption(c, title, credit, brand) -> str:
    lead = c.lead()
    lines = [f"📰 {title}"]
    summ = first_sentence(lead.summary)
    if summ and summ.lower()[:40] != title.lower()[:40]:
        lines += ["", summ]
    lines += ["", brand.get("hashtags", "")]
    return "\n".join(lines).strip()


GENERIC_IMAGES: set[str] = set()

# ---------------------------------------------------------------- Haber seçimi
# Bağımsız haber sayfası tarzı: alıntılı / insan hikâyesi / gündemi sarsan haberler öne,
# protokol ve tören haberleri geriye.
PROTOKOL = ["forum", "zirve", "konsey", "tören", "törenle", "resepsiyon", "tebrik", "kutladı", "kutlama",
            "paylaşımı", "mesajı", "anma", "ziyaret etti", "kabul etti", "görüştü", "bir araya geldi",
            "katıldı", "toplantısı", "çalıştayı", "işbirliği", "imza töreni"]
CEKICI = ["istifa", "tepki", "itiraf", "sert", "olay", "ilk kez", "yüzde", "zam", "maaş", "fiyat",
          "tutuklandı", "gözaltı", "karar", "rekor", "açıkladı", "çağrı", "uyardı", "iddia",
          # asayiş / olay / magazin-gündem
          "öldürdü", "öldürüldü", "cinayet", "silahlı", "bıçak", "saldırı", "patlama", "yangın", "kaza",
          "deprem", "kayıp", "tahliye", "suç duyurusu", "iftira", "dava", "boşan", "skandal", "ifşa",
          "ünlü", "oyuncu", "şarkıcı", "fenomen", "gazeteci"]


def _tr_low(t: str) -> str:
    return t.replace("I", "ı").replace("İ", "i").lower()


def excluded(c, words) -> bool:
    """Başlık/özetlerinde hariç tutulan bir ifade geçen haber (ör. basketbol) paylaşılmaz."""
    if not words:
        return False
    text = " " + _tr_low(" ".join(i.title + " " + (i.summary or "") for i in c.items)) + " "
    for w in words:
        if re.search(r"(?<![a-zçğıöşü0-9])" + re.escape(_tr_low(str(w))), text):
            return True
    return False


SPOR = ["maç", "gol", "lig", "transfer", "teknik direktör", "hakem", "penaltı", "şampiyonlar ligi",
        "avrupa ligi", "konferans ligi", "süper lig", "milli takım", "galatasaray", "fenerbahçe", "beşiktaş",
        "trabzonspor", "derbi", "futbol", "uefa", "fifa", "skor", "deplasman"]


def is_sport(text: str) -> bool:
    t = " " + _tr_low(text) + " "
    return sum(1 for w in SPOR if re.search(r"(?<![a-zçğıöşü])" + re.escape(w), t)) >= 1


# Asıl değeri bir video/görüntü olan haberler: video paylaşamadığımız için fotoğrafla anlamsız kalır
VIDEO_HABER = ["kameraya yansıdı", "kameraya yansıyan", "kamerada", "kameraya takıldı", "o anlar", "anlar kamera",
               "viral", "izlettik", "milyon izlen", "milyonlarca izlen", "sosyal medyada gündem oldu",
               "sosyal medyayı salladı", "görüntüler ortaya çıktı", "görüntüleri ortaya çıktı", "ıslattı",
               "ıslanan", "cep telefonuyla kayd"]
CIDDI = ["öldü", "hayatını kaybetti", "can verdi", "ölü", "yaralı", "yaralandı", "tutuklandı", "gözaltı",
         "yakalandı", "saldırı", "patlama", "deprem", "yangın", "cinayet", "soruşturma", "bıçak", "silah"]


def video_story(c) -> bool:
    """Haberin asıl konusu bir video/görüntü ise (başlığa göre) ve ciddi bir sonuç yoksa True."""
    t = _tr_low(" ".join(i.title for i in c.items[:4]))
    return any(w in t for w in VIDEO_HABER) and not any(w in t for w in CIDDI)


# Kültür-sanat etkinliği haberleri (konser, sergi, şiir, prömiyer…): sayfada etkileşim getirmiyor
ETKINLIK = ["konser", "sergi", "sergisi", "festival", "şiir", "beste", "bestelen", "seslendirdi", "tiyatro",
            "prömiyer", "galası", "gala gecesi", "sahnelen", "kitabı", "kitap tanıtım", "söyleşi", "panelde", "paneli düzenlendi", "sempozyum",
            "anma programı", "anma töreni", "etkinliği", "etkinlik", "resital", "orkestra", "operası", "opera sanatçı", "balesi", "bale gösteri",
            "fotoğraf sergisi", "film gösterimi", "ödül töreni", "ödülü aldı", "ödülüne layık"]
SKANDAL = ["öldü", "hayatını kaybetti", "vefat", "tutuklandı", "gözaltı", "soruşturma", "iptal edildi",
           "yasaklandı", "tepki", "skandal", "saldırı", "kavga", "yakalandı", "operasyon", "derbi", "maç"]


def event_story(c) -> bool:
    """Kültür-sanat etkinliği haberi mi (başlığa göre); ölüm/yasak/skandal gibi bir gelişme varsa değil."""
    t = _tr_low(" ".join(i.title for i in c.items[:4]))
    return any(re.search(r"(?<![a-zçğıöşü])" + re.escape(w), t) for w in ETKINLIK) and not any(w in t for w in SKANDAL)


# Kurum/örgüt basın açıklamaları ve eylem çağrıları (somut olay yok): sayfada ilgi çekmiyor
ORGUT = ["platformu", "platform", "derneği", "dernek", "sendikası", "sendika", "inisiyatifi", "şubesi", "konfederasyon",
         "odası", "meclisi", "kadın meclis", "kolektif", "girişimi", "il örgütü", "ilçe örgütü", "gençliği"]
CAGRI = ["çağırdı", "çağrı", "basın açıklaması", "açıklama yaptı", "eylem yaptı",
         "eylem düzenledi", "yürüyüş düzenledi", "miting", "nöbet tuttu", "imza kampanyası", "anma", "andı",
         "sokağa çağırdı", "toplandı", "pankart", "bildiri"]


def statement_story(c) -> bool:
    t = _tr_low(" ".join(i.title for i in c.items[:4]))
    return any(w in t for w in ORGUT) and any(w in t for w in CAGRI) and not any(w in t for w in CIDDI)


def sport_story(c) -> bool:
    """Spor haberi mi: spor bölümünden gelen bağlantı ya da başlıklarda en az 2 spor kelimesi."""
    if any("/spor" in i.link.lower() for i in c.items):
        return True
    t = " " + _tr_low(" ".join(i.title for i in c.items[:4])) + " "
    return sum(1 for w in SPOR if re.search(r"(?<![a-zçğıöşü])" + re.escape(w), t)) >= 2


def important_sport(c, teams) -> bool:
    t = _tr_low(" ".join(i.title + " " + (i.summary or "")[:300] for i in c.items[:4]))
    return any(_tr_low(k) in t for k in teams)


# Bir haberin YENİ GELİŞMESİNİ gösteren kelime gövdeleri (gözaltı -> tutuklandı -> tahliye gibi)
GELISME = ["tutuk", "tahli", "serbe", "beraa", "istif", "öldü", "hayat", "yakal", "gözal", "itira", "yanıt",
           "hapis", "cezas", "mahkû", "sevk", "ifade", "görev", "atand", "ihrac", "kabul", "redde", "onayl", "iptal"]


def new_development(title: str, old_raw: set) -> bool:
    """Yeni başlık, eski haberde olmayan bir gelişme içeriyorsa (ör. önce gözaltı, şimdi tutuklama) True."""
    tt = vtokens(title)
    return any(t.startswith(g) for t in tt for g in GELISME if not any(o.startswith(g) for o in old_raw))


# Tanınmış kişi + hukuki gelişme: sayfada en çok etkileşim alan haber türü
UNLU = ["bakan", "milletvekili", "vekil", "belediye başkanı", "başkanı", "genel başkan", "lideri", "valisi",
        "büyükelçi", "eski ", "ünlü", "oyuncu", "şarkıcı", "sanatçı", "sunucu", "fenomen", "iş insanı",
        "iş adamı", "gazeteci", "futbolcu", "teknik direktör", "rektör", "başsavcı", "general", "bürokrat"]
HUKUK = ["soruşturma", "gözaltı", "tutuklan", "tutuklama", "ifade", "tahliye", "dava", "iddianame", "hapis",
         "savcılık", "mahkeme", "hâkim", "hakim karşısında", "yargılan", "beraat", "ceza", "operasyon",
         "adli kontrol", "yurt dışı çıkış yasağı", "suçlama", "rüşvet", "yolsuzluk"]


def interest_score(c) -> float:
    t = " " + " ".join(i.title.lower() for i in c.items[:6]) + " "
    lead = c.lead().title
    score = min(len(c.groups), 8)                       # haberin büyüklüğü (en fazla 8 puan)
    if any(getattr(i, "social", False) for i in c.items):
        score += 4                                      # BPT/Muhbir gibi hızlı sayfaların gündemi: öne al
    if re.search(r"^[^:]{3,60}:\s", lead) or "\"" in lead or "“" in lead or "'" in lead[:1]:
        score += 2.5                                    # "Kişi: söz" biçimi / doğrudan alıntı
    if any(i.independent for i in c.items):
        score += 1.5                                    # bağımsız sitelerde de yer alıyor
    score += 0.5 * sum(1 for w in CEKICI if w in t)
    tl = _tr_low(t)
    if any(w in tl for w in UNLU) and any(w in tl for w in HUKUK):
        score += 4                                      # tanınmış kişi + soruşturma/tutuklama/ifade
        if re.search(r"^[^:]{3,60}:\s", lead) or "“" in lead or "\"" in lead:
            score += 1.5                                # üstüne kişinin kendi sözü varsa
    score -= 3 * sum(1 for w in PROTOKOL if w in t)
    if c.latest:
        age_h = (datetime.now(timezone.utc) - c.latest).total_seconds() / 3600
        score -= age_h                                  # eskidikçe geriye
    return score


# ---------------------------------------------------------------- Yeni haber bulma
def find_new(cfg, st):
    v = cfg["verify"]
    log("Kaynaklar taranıyor…")
    items = fetch_all(cfg["sources"], v["max_age_hours"], log, cfg.get("exclude_url"))
    items += fetch_x(cfg.get("x_accounts", []), st, log)
    # Aynı görsel birden fazla FARKLI habere eklenmişse bu bir "son dakika" kartı / varsayılan görseldir
    from collections import defaultdict
    by_img = defaultdict(set)
    for it in items:
        if it.image:
            by_img[it.image.split("?")[0]].add(it.title.strip().lower()[:40])
    GENERIC_IMAGES.clear()
    GENERIC_IMAGES.update(u for u, titles in by_img.items() if len(titles) >= 2)
    if GENERIC_IMAGES:
        log(f"  {len(GENERIC_IMAGES)} ortak/varsayılan görsel ayıklandı")
    clusters = cluster(items, v["similarity"])
    ok = verified(clusters, v["min_groups"], v["require_anchor"], v.get("fast_lane_minutes", 0))
    log(f"{len(items)} haber, {len(clusters)} küme, {len(ok)} doğrulanmış küme")
    excl = [w.strip() for w in cfg.get("exclude", []) if str(w).strip()]
    # Konu çeşitliliği: son paylaşımların konuları
    last = st.get("posted", [])[-3:]
    last_toks = [{t for t in vtokens(p["title"] + " " + p.get("metin", "")[:200]) if vstrong(t)} for p in last]
    last_sport = sum(1 for p in last[-2:] if is_sport(p["title"] + " " + p.get("metin", "")))
    # Son 36 saatte paylaşılanların başlık + metinlerinden ayırt edici kelimeler (tekrar kontrolü için)
    now = datetime.now(timezone.utc)
    recent_raw = []
    for p in st.get("posted", []):
        if now - datetime.fromisoformat(p["at"]) < timedelta(hours=36):
            raw = vtokens(p["title"] + " " + p.get("metin", ""))
            recent_raw.append(({t for t in raw if vstrong(t)}, raw))
    # Kesin tekrar kontrolü: son 48 saatte paylaşılan haberlerin bağlantıları ve başlık kelimeleri
    recent_links, recent_titles = set(), []
    for p in st.get("posted", []):
        if now - datetime.fromisoformat(p["at"]) < timedelta(hours=48):
            for src in p.get("sources", []):
                m = re.search(r"https?://\S+", src)
                if m:
                    recent_links.add(m.group(0).rstrip(").,"))
            recent_titles.append(vtokens(p["title"]))

    def same_story(c) -> bool:
        if any(i.link in recent_links for i in c.items):
            return True                          # aynı haber bağlantısı daha önce paylaşılmış
        for i in c.items:
            tt = vtokens(i.title)
            for old in recent_titles:
                if tt and old and len(tt & old) / len(tt | old) >= 0.7:
                    return True                  # başlık neredeyse aynı (zayıf kelimeler dahil)
        return False

    fresh = []
    def score(c):
        sc = interest_score(c)
        if is_sport(" ".join(i.title for i in c.items[:4])):
            sc -= 3 * last_sport                    # son paylaşımlar sporsa sporu geriye at
        return sc

    for c in sorted(ok, key=score, reverse=True):
        if excluded(c, excl):
            continue
        if cfg.get("spor_onemli") and sport_story(c) and not important_sport(c, cfg["spor_onemli"]):
            continue                                 # önemsiz takımların spor haberleri paylaşılmaz
        # Aynı konunun devamı (ör. aynı maçın ikinci haberi) son 3 paylaşımdan biriyle 2+ özel isim paylaşıyorsa atla
        lt = {t for t in vtokens(c.lead().title) if vstrong(t)}
        sport_now = is_sport(c.lead().title)
        if any((len(lt & pt) >= 2 or (sport_now and lt & pt and is_sport(p["title"])))
               and not new_development(c.lead().title, vtokens(p["title"] + " " + p.get("metin", "")))
               for pt, p in zip(last_toks, last)):
            continue
        if same_story(c):
            continue
        if video_story(c):
            continue
        if event_story(c):
            continue
        if statement_story(c):
            continue                                 # dernek/platform/sendika açıklamaları ve eylem çağrıları                                 # konser/sergi/şiir gibi etkinlik haberleri                                 # videosu olmadan anlaşılmayan "o anlar" haberleri
        fp = c.fingerprint
        titles = [i.title for i in c.items]
        lead_t = c.lead().title
        if any((similarity(fp, set(s["fp"])) >= 0.5 or is_duplicate_title(titles, set(s.get("tok", []))))
               and not new_development(lead_t, set(s["fp"]) | set(s.get("tok", [])))
               for s in st["seen"]) or any(is_duplicate_title(titles, pt) and not new_development(lead_t, raw)
                                          for pt, raw in recent_raw):
            continue
        fresh.append(c)
    return fresh


def recently_posted(st, minutes: int) -> bool:
    if not st["posted"]:
        return False
    last = datetime.fromisoformat(st["posted"][-1]["at"])
    return datetime.now(timezone.utc) - last < timedelta(minutes=minutes)


def load_local_keys():
    """Bilgisayarda çalışırken anahtarları klasördeki anahtarlar.txt dosyasından okur (ANAHTAR=değer)."""
    f = ROOT / "anahtarlar.txt"
    if not f.exists():
        return
    for line in f.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            if v.strip():
                os.environ.setdefault(k.strip(), v.strip())


def main():
    dry = "--dry-run" in sys.argv
    load_local_keys()
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    pub = cfg["publish"]
    st = load_state()
    st.setdefault("seen", []); st.setdefault("posted", [])
    OUT.mkdir(exist_ok=True)

    fb = None
    if not dry:
        page_id = os.environ.get("FB_PAGE_ID") or str(pub.get("page_id", ""))
        if not page_id or not os.environ.get("FB_PAGE_TOKEN"):
            sys.exit("Eksik ayar: FB_PAGE_TOKEN gizli anahtarı (ve config.yaml'da page_id) gerekli. README'ye bak.")
        fb = FacebookPage(page_id, os.environ["FB_PAGE_TOKEN"], pub["graph_version"])
        if recently_posted(st, pub["min_gap_minutes"]):
            log(f"Son paylaşımın üzerinden {pub['min_gap_minutes']} dk geçmedi, bu tur atlanıyor.")
            return

    sent = 0
    tried = 0
    for c in find_new(cfg, st):
        if sent >= pub["max_per_run"]:
            break
        lead = c.lead()
        # Görsel adayları: önce RSS görselleri, sonra haber sayfalarının paylaşım görselleri.
        # Son dakika kartı / logo / küçük ya da grafik görseller elenir; uygun yoksa düz zemin kullanılır.
        site_items = [i for i in c.usable if not getattr(i, "social", False)]   # X fotoğrafları kullanılmaz
        cands = [(i.image, i.source) for i in sorted(site_items, key=lambda i: not i.anchor) if i.image]
        cands += [(og_image(i.link), i.source) for i in sorted(site_items, key=lambda i: not i.anchor)[:3]]
        cands = [(u, src) for u, src in cands if u and u.split("?")[0] not in GENERIC_IMAGES]
        story = lead.title + " — " + (lead.summary or "")[:250]
        model = cfg.get("writer", {}).get("model", "claude-haiku-5-5")
        img, credit = pick_photo(cands, log, check=lambda im: writer.photo_matches(im, story, model, log))
        title = lead.title
        pid = hashlib.sha1(" ".join(sorted(c.fingerprint)).encode()).hexdigest()[:10]
        path = OUT / f"{pid}.jpg"
        tried += 1
        if tried > 3:
            break
        # Aynı olayın farklı anlatımla ikinci kez paylaşılmasını engelle (yapay zekâ karşılaştırması, son 24 saat)
        now_ = datetime.now(timezone.utc)
        recent_titles24 = [p["title"] for p in reversed(st.get("posted", []))
                           if now_ - datetime.fromisoformat(p["at"]) < timedelta(hours=24)]
        mine = {t for t in story_tokens(c)}
        near = [t for t in recent_titles24 if mine & {x for x in vtokens(t) if vstrong(x)}]
        dup = writer.already_posted(story, near, model, log) if near else None
        if dup:
            log(f"  Aynı olay zaten paylaşıldı: {dup[:70]}")
            st["seen"].append({"fp": sorted(c.fingerprint), "tok": sorted(story_tokens(c))[:80],
                               "at": now_.isoformat()})
            continue
        w = writer.write(c, cfg.get("writer", {}).get("model", "claude-haiku-5-5"), log)
        if w is None:
            fails = st.setdefault("fails", {})
            # Küme büyüdükçe parmak izi değişir; denemeleri haberin ilk bağlantısına göre say
            fkey = hashlib.sha1(min(i.link for i in c.items).encode()).hexdigest()[:10]
            fails[fkey] = fails.get(fkey, 0) + 1
            if len(fails) > 300:
                st["fails"] = fails = dict(list(fails.items())[-150:])
            if fails[fkey] >= 3:   # 3 turda da yazılamadıysa bu haberden vazgeç
                st["seen"].append({"fp": sorted(c.fingerprint), "tok": sorted(story_tokens(c))[:80],
                                   "at": datetime.now(timezone.utc).isoformat()})
                fails.pop(fkey, None)
            log("  Metin yazılamadı; bu haber bu tur paylaşılmıyor.")
            continue
        if w.get("category") == "SPOR" and cfg.get("spor_onemli") and not important_sport(c, cfg["spor_onemli"]):
            # Spor bölümünden gelmeyen (ör. X) ama yapay zekânın SPOR dediği haberler de önemli takım kuralına uyar
            st["seen"].append({"fp": sorted(c.fingerprint), "tok": sorted(story_tokens(c))[:80],
                               "at": datetime.now(timezone.utc).isoformat()})
            log("  Önemli takımlardan biri değil; spor haberi atlandı.")
            continue
        if len(w.get("people") or []) == 2:
            # İki tanınmış kişi arasındaki haber: ikisinin fotoğrafı yan yana (dikkat çekici), varsa tercih edilir
            pair = [wikimedia_photo(n, log)[0] for n in w["people"]]
            if all(pair):
                img, credit = people_collage(pair), "Wikimedia Commons"
        if img is None and w.get("person"):
            img, credit = wikimedia_photo(w["person"], log)
        if img is None:
            # Fotoğrafsız (düz yeşil) kart paylaşılmaz; haber sitelerine görsel düşerse sonraki turlarda tekrar denenir
            fails = st.setdefault("fails", {})
            fkey = hashlib.sha1(min(i.link for i in c.items).encode()).hexdigest()[:10]
            fails[fkey] = fails.get(fkey, 0) + 1
            if fails[fkey] >= 4:
                st["seen"].append({"fp": sorted(c.fingerprint), "tok": sorted(story_tokens(c))[:80],
                                   "at": datetime.now(timezone.utc).isoformat()})
                fails.pop(fkey, None)
            log("  Uygun fotoğraf yok; bu haber bu tur paylaşılmıyor.")
            continue
        sc = w.get("score")
        if sc:
            # Skor bandı yalnızca haberin ASIL konusu maç sonucuysa: başlıklardan birinde skor ya da iki takımın adı geçmeli
            heads = [_tr_low(i.title) for i in c.items]
            hs, as_ = sc["home_score"], sc["away_score"]
            pat = re.compile(rf"\b{hs}\s*[-–]\s*{as_}\b|\b{as_}\s*[-–]\s*{hs}\b")
            names = [_tr_low(sc["home"]).split()[0][:5], _tr_low(sc["away"]).split()[0][:5]]
            if not any(pat.search(h) or all(n in h for n in names) for h in heads):
                log("  Skor bandı kaldırıldı (haber maç sonucu değil).")
                w["score"] = None
        label = w["category"] or label_for(c)
        render_card(title, img, body=w["text"], label=label, brand=cfg["brand"], theme=cfg["theme"], score=w.get("score"),
                    out_path=path, footer="FOTO: WIKIMEDIA COMMONS" if credit == "Wikimedia Commons" else "")
        caption = writer.plain(w["text"])
        tags = cfg["brand"].get("hashtags", "").strip()
        if tags:
            caption += "\n\n" + tags
        links = "\n".join(f"  {i.source}: {i.link}" for i in c.items[:6])
        now = datetime.now(timezone.utc).isoformat()
        # Aynı haber bir daha denenmesin (paylaşım hata verse bile)
        st["seen"].append({"fp": sorted(c.fingerprint), "tok": sorted(story_tokens(c, caption))[:80], "at": now})

        if dry:
            log(f"\n[{pid}] {path.name}\n{caption}\nKaynaklar:\n{links}\n")
            sent += 1
            continue
        try:
            post_id = fb.post_photo(path.read_bytes(), caption)
        except Exception as e:
            log(f"HATA paylaşım: {e}")
            continue
        st["posted"].append({"id": pid, "post_id": post_id, "title": title, "at": now,
                             "yazim": w.get("mode"), "metin": caption,
                             "sources": [f"{i.source}: {i.link}" for i in c.items[:6]]})
        log(f"Paylaşıldı: {title} -> {post_id}\nKaynaklar:\n{links}")
        sent += 1

    if writer.LAST_ERRORS:
        st["fail_log"] = (st.get("fail_log", []) + [f"{datetime.now(timezone.utc).isoformat()[:16]} {e}"
                                                    for e in writer.LAST_ERRORS])[-40:]
        writer.LAST_ERRORS.clear()
    if not sent:
        log("Yeni doğrulanmış haber yok.")
    if not dry:
        save_state(st)


if __name__ == "__main__":
    main()

"""
Wills Eye Clinical Assistant — Backend
Indexa el PDF (texto + imágenes) y expone la API.
Ejecutar en Codespaces:  python main.py
"""
from pathlib import Path
import json, re, sys, os

BASE         = Path(__file__).resolve().parent
PDF_PATH     = BASE / "The Wills Eye Manual 7th.pdf"
IMAGES_DIR   = BASE / "wills_images"
INDEX_PATH   = BASE / "wills_index.json"
FRONTEND_DIR = BASE / "frontend"

try:
    import fitz  # PyMuPDF
except ImportError:
    sys.exit("Falta PyMuPDF. Ejecuta:  pip install pymupdf")

try:
    from fastapi import FastAPI
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.staticfiles import StaticFiles
    from pydantic import BaseModel
    import uvicorn
except ImportError:
    sys.exit("Falta FastAPI/Uvicorn. Ejecuta:  pip install fastapi uvicorn")


# ────────────────────────────────────────────────────────────
# INDEXACIÓN DEL PDF
# ────────────────────────────────────────────────────────────
CHAP_RE  = re.compile(r"Chapter\s+(\d+)\b")
TOKEN_RE = re.compile(r"[a-záéíóúñü0-9]+", re.IGNORECASE)


def find_pdf() -> Path:
    if PDF_PATH.exists():
        return PDF_PATH
    pdfs = sorted(BASE.glob("*.pdf"))
    if pdfs:
        print(f"[index] Usando PDF alternativo: {pdfs[0].name}")
        return pdfs[0]
    sys.exit(
        f"\n❌ No se encontró ningún PDF en:\n   {BASE}\n"
        "   Coloca 'The Wills Eye Manual 7th.pdf' junto a main.py.\n"
    )


def build_index() -> dict:
    if INDEX_PATH.exists():
        try:
            data = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
            if data.get("pages"):
                print(f"[index] Cargado desde caché ({len(data['pages'])} páginas).")
                return data
        except Exception:
            pass

    pdf_path = find_pdf()
    print(f"[index] Indexando: {pdf_path.name} …")
    IMAGES_DIR.mkdir(exist_ok=True)

    doc = fitz.open(pdf_path)
    pages, chapters = [], []
    current_chapter = ""
    total_imgs = 0

    for i, page in enumerate(doc):
        raw  = page.get_text("text") or ""
        text = re.sub(r"\s+", " ", raw).strip()

        m = CHAP_RE.search(text[:600])
        if m:
            new_ch = f"Chapter {m.group(1)}"
            if not chapters or chapters[-1]["title"] != new_ch:
                chapters.append({"title": new_ch, "page": i + 1})
                current_chapter = new_ch

        pages.append({"page": i + 1, "text": text, "chapter": current_chapter})

        try:
            imgs = sorted(page.get_images(full=True),
                          key=lambda x: -(x[2] * x[3]))[:3]
            for j, img in enumerate(imgs):
                xref = img[0]
                pix = fitz.Pixmap(doc, xref)
                if pix.width < 100 or pix.height < 100:
                    pix = None
                    continue
                if pix.n - pix.alpha > 3:
                    pix = fitz.Pixmap(fitz.csRGB, pix)
                dest = IMAGES_DIR / f"page_{i+1}_{j}.png"
                if not dest.exists():
                    pix.save(str(dest))
                    total_imgs += 1
                pix = None
        except Exception:
            pass

        if (i + 1) % 50 == 0:
            print(f"[index]   → {i+1}/{len(doc)} páginas …")

    doc.close()

    index = {"pages": pages, "chapters": chapters}
    INDEX_PATH.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    print(f"[index] ✅ {len(pages)} páginas · {len(chapters)} capítulos · {total_imgs} imágenes nuevas.")
    return index


def tokenize(s: str) -> list[str]:
    return [t for t in TOKEN_RE.findall(s.lower()) if len(t) > 2]


def search(q: str, k: int = 5, chapter: str | None = None) -> list[dict]:
    idx = get_index()
    terms = tokenize(q)
    if not terms:
        return []
    results = []
    for p in idx["pages"]:
        if chapter and p["chapter"] != chapter:
            continue
        tl = p["text"].lower()
        if not tl:
            continue
        score = 0
        first = None
        for t in terms:
            c = tl.count(t)
            if c:
                score += c
                pos = tl.find(t)
                if first is None or pos < first:
                    first = pos
        if score:
            start = max(0, first - 120)
            snippet = p["text"][start:start + 320]
            results.append({
                "page": p["page"],
                "chapter": p["chapter"],
                "text": snippet,
                "score": score,
            })
    results.sort(key=lambda x: -x["score"])
    return results[:k]


# ────────────────────────────────────────────────────────────
# FASTAPI
# ────────────────────────────────────────────────────────────
INDEX: dict | None = None


def get_index() -> dict:
    global INDEX
    if INDEX is None:
        INDEX = build_index()
    return INDEX


app = FastAPI(title="Wills Eye Clinical Assistant API")
app.add_middleware(CORSMiddleware, allow_origins=["*"],
                   allow_methods=["*"], allow_headers=["*"])


class AskBody(BaseModel):
    case_text: str = ""
    question: str  = ""
    mode: str      = "wills"
    k: int         = 6


@app.get("/api/toc")
def api_toc():
    idx = get_index()
    return {"chapters": idx["chapters"]}


@app.get("/api/search")
def api_search(q: str, k: int = 5, chapter: str | None = None):
    return {"hits": search(q, k, chapter)}


@app.get("/api/images")
def api_images(chapter: str | None = None, limit: int = 12):
    idx = get_index()
    out = []
    for f in sorted(IMAGES_DIR.glob("page_*.png")):
        m = re.match(r"page_(\d+)_(\d+)\.png", f.name)
        if not m:
            continue
        pnum = int(m.group(1))
        ch = next((p["chapter"] for p in idx["pages"] if p["page"] == pnum), "")
        if chapter and ch != chapter:
            continue
        out.append({"url": f"/images/{f.name}", "page": pnum, "chapter": ch})
        if len(out) >= limit:
            break
    return {"images": out}


@app.post("/api/ask")
def api_ask(body: AskBody):
    query = (body.case_text or body.question or "").strip()
    if not query:
        return {"answer": "Escribe un caso clínico o una pregunta.",
                "sources": [], "grounded": False}

    hits = search(query, body.k)
    if not hits:
        return {"answer": "No se encontraron pasajes relevantes en el índice.",
                "sources": [], "grounded": False}

    lines = [f"Pasajes relevantes del Wills Eye Manual (7.ª ed.) para: \"{query[:80]}\"", ""]
    for h in hits[:3]:
        lines.append(f"• [p. {h['page']} · {h['chapter'] or '—'}] {h['text'][:320]}…")
        lines.append("")

    return {
        "answer": "\n".join(lines),
        "sources": [{"page": h["page"], "chapter": h["chapter"],
                     "snippet": h["text"]} for h in hits],
        "grounded": True,
    }


# ────────────────────────────────────────────────────────────
# ESTÁTICOS (imágenes + frontend)
# ────────────────────────────────────────────────────────────
# FIX: forzar indexación ANTES de montar /images,
#      para que la carpeta wills_images exista siempre.
print("[startup] Preparando índice e imágenes (1-3 min la primera vez)…")
get_index()                            # fuerza build_index() si no había caché
IMAGES_DIR.mkdir(exist_ok=True)        # crea la carpeta aunque esté vacía
n_imgs = len(list(IMAGES_DIR.glob("page_*.png")))
print(f"[startup] Imágenes disponibles: {n_imgs}")

# check_dir=False → montar aunque la carpeta esté vacía
app.mount("/images", StaticFiles(directory=str(IMAGES_DIR), check_dir=False), name="images")

if FRONTEND_DIR.exists() and (FRONTEND_DIR / "index.html").exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
else:
    @app.get("/")
    def _missing():
        return {"error": "Falta frontend/index.html junto a main.py"}


# ────────────────────────────────────────────────────────────
# ARRANQUE (compatible con Codespaces)
# ────────────────────────────────────────────────────────────
if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    print(f"→ Servidor en http://0.0.0.0:{port}")
    print(f"→ En Codespaces: clic en 'Open in browser' cuando aparezca el aviso del puerto {port}\n")
    uvicorn.run(app, host="0.0.0.0", port=port, reload=False)

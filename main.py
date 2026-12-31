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

    # Regex mejorados
    CHAP_RE       = re.compile(r"\bChapter\s+(\d+)\b")
    SEC_START_RE  = re.compile(r"^\s*(\d{1,2})\.(\d{1,2})\b")   # "3.1 ..." al inicio de página

    for i, page in enumerate(doc):
        raw  = page.get_text("text") or ""
        text = re.sub(r"\s+", " ", raw).strip()
        text_head = text[:200].lstrip()

        # 1) Detectar TODAS las menciones "Chapter N" en la página
        chap_matches = CHAP_RE.findall(text)
        for c in chap_matches:
            new_ch = f"Chapter {c}"
            if not any(ch["title"] == new_ch for ch in chapters):
                chapters.append({"title": new_ch, "page": i + 1})

        # 2) Detectar "N.M" al inicio de página → capítulo N
        sec_start = SEC_START_RE.match(text_head)
        if sec_start:
            ch_num = sec_start.group(1)
            new_ch = f"Chapter {ch_num}"
            if not any(ch["title"] == new_ch for ch in chapters):
                chapters.append({"title": new_ch, "page": i + 1})

        # 3) Actualizar current_chapter con prioridad
        if chap_matches:
            current_chapter = f"Chapter {chap_matches[-1]}"
        elif sec_start:
            current_chapter = f"Chapter {sec_start.group(1)}"

        pages.append({"page": i + 1, "text": text, "chapter": current_chapter})

        # 4) Extracción de imágenes (bajé el mínimo de 100→60 px para captar más)
        try:
            imgs = sorted(page.get_images(full=True),
                          key=lambda x: -(x[2] * x[3]))[:3]
            for j, img in enumerate(imgs):
                xref = img[0]
                pix = fitz.Pixmap(doc, xref)
                if pix.width < 60 or pix.height < 60:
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

import io
import json

from pypdf import PdfReader

from agenti.llm import chiama_llm_json

MAX_CV_JSON = 4096  # byte UTF-8 accettati da /session/start

SYSTEM_PROMPT = """
<role>
Sei un parser di CV. Estrai dal testo solo le competenze e i progetti.
</role>

<instructions>
1. Non inventare nulla: se un'informazione non c'è, lascia la lista vuota.
2. "competenze" sono linguaggi di programmazione, strumenti informatici utilizzati, tecnologie e soft skill citati.
3. "progetti" sono esperienze scolastiche, personali o lavorative descritte, compresi progetti realizzati.
4. Rispondi in italiano.
</instructions>

<output_format>
Rispondi solo con un JSON valido:
{
  "competenze": ["string"],
  "progetti": ["string"]
}
</output_format>
"""


def dimensione_cv(cv_json: dict) -> int:
    return len(json.dumps(cv_json, ensure_ascii=False).encode("utf-8"))


def _riduci(cv_json: dict) -> dict:
    """Toglie le ultime voci dalla lista piu' lunga finche' il CV rientra in MAX_CV_JSON."""
    while dimensione_cv(cv_json) > MAX_CV_JSON:
        voci = max((v for v in cv_json.values() if isinstance(v, list)), key=len, default=None)
        if not voci:
            raise ValueError("Il CV e' troppo lungo.")
        voci.pop()
    return cv_json


def estrai_testo_pdf(contenuto: bytes) -> str:
    """Estrae il testo da un PDF caricato in memoria."""
    try:
        lettore = PdfReader(io.BytesIO(contenuto))
        pagine = [(pagina.extract_text() or "") for pagina in lettore.pages]
    except Exception as e:
        raise ValueError("PDF non leggibile.") from e
    return "\n".join(pagine).strip()


async def estrai_cv_json(contenuto: bytes) -> dict:
    """Trasforma il PDF in JSON strutturato usando il wrapper LLM."""
    testo = estrai_testo_pdf(contenuto)
    if not testo:
        raise ValueError("Il PDF non contiene testo estraibile.")

    cv_json = await chiama_llm_json(
        system_prompt=SYSTEM_PROMPT,
        user_prompt=testo,
        temperature=0.2,
    )
    return _riduci(cv_json)

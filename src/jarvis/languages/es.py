"""Spanish (español). A template for adding a language: copy this file to <code>.py and translate it."""

from . import Language

LANGUAGE = Language(
    code="es",
    name="Spanish",
    native="español",
    # Kokoro's Spanish voices: em_alex, em_santa (men), ef_dora (woman). Phonon's 31M model and Piper's
    # voices here are English only, so Spanish is spoken by Kokoro whatever the main engine is.
    voices={"kokoro": "em_alex"},
    yes=("sí", "si", "claro", "vale", "dale", "de acuerdo", "hazlo", "adelante", "confirmo", "confirmado",
         "por supuesto", "ok", "okey"),
    # not "para" (also "for") or "nada": a yes with them in it would count as a no
    no=("no", "cancela", "cancelar", "cancélalo", "detente", "negativo"),
    exit=("adiós", "adios", "hasta luego", "deja de escuchar", "apágate", "eso es todo"),
    hush=(r"para(?:\s+ya)?", r"detente", r"basta(?:\s+ya)?", r"olvídalo|olvidalo", r"cancela(?:\s+eso)?",
          r"silencio", r"cállate|callate", r"ya\s+está|ya\s+esta", r"suficiente", r"sáltalo|saltalo"),
    phrases={
        "signing_off": "Muy bien. Me despido.",
        "yes_or_no": "¿Sí o no?",
        "no_answer": "No tengo una respuesta para eso.",
        "no_model": "Lo siento, no pude conectar con mi modelo de lenguaje.",
        "reminder": "Recordatorio: {text}",
        "sample": "Buenas tardes. Hace 42 grados y está despejado, y tu próxima reunión es a las tres.",
    },
    voice_options={"kokoro": ("em_alex", "em_santa", "ef_dora")},
    digits=("cero", "uno", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve"),
    degrees=(" grados", " grados centígrados", " grados"),
    hallucinations=frozenset({"", "gracias", "gracias por ver", "subtítulos realizados por la comunidad de amara.org",
                              "adiós", "eh", "mm"}),
)

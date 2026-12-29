"""Public CLI and local wiki in Italian, without any API or credentials."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import second_brain


ROOT = Path(__file__).resolve().parent


class ItalianWiki(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "progetto"

    def cli(self, *args, lang="it", data=b"", status=0, script="second_brain.py"):
        command = [sys.executable, "-IB", ROOT / script, "--home", self.home]
        if lang:
            command.extend(["--lang", lang])
        result = subprocess.run(command + list(args), capture_output=True, input=data,
                                env={}, timeout=20)
        self.assertEqual(result.returncode, status, result.stderr)
        return result

    def test_italian_empty_and_outcomes(self):
        blank = second_brain.render([], "it")
        self.assertIn('<html lang="it">', blank)
        self.assertIn("Nessuna registrazione.", blank)
        rows = [dict(event=dict(id=str(i), agent="A", action="Verifica",
                                detail="report", outcome=outcome),
                     status=("local", "pending", "verified", "local")[i],
                     action_hex=str(i) * 64, version=i+1, page_id=str(i))
                for i, outcome in enumerate(("done", "failed", "unknown", "cancelled"))]
        html = second_brain.render(rows, "it")
        for text in ("Solo in locale", "In attesa", "Verificata", "Completato",
                     "Non riuscito", "Sconosciuto", "Annullato", "Versione",
                     "Agente", "Esito", "Ricevuta", "Ultima azione per agente",
                     "Identificativi della registrazione", "Cronologia del progetto",
                     "Prima le più recenti", "Torna in alto"):
            self.assertIn(text, html)

    def test_project_page_and_language_switch(self):
        self.cli("page", "--title", "Città", data=b"Prova <esempio>")
        for lang, expected, title in (("it", "it", "Wiki personale"),
                                     ("en", "en", "Personal wiki"),
                                     ("ru", "ru", "Личная вики"),
                                     (None, "ru", "Личная вики")):
            out = json.loads(self.cli("wiki", lang=lang).stdout)
            self.assertEqual(out, dict(lang=expected, count=0, wiki="wiki.html"))
            page = (self.home / "wiki.html").read_text(encoding="utf-8")
            self.assertIn('<html lang="' + expected + '">', page)
            self.assertIn(title, page)
            self.assertIn("Città", page)
            self.assertIn("Prova &lt;esempio&gt;", page)
            if lang == "it":
                self.assertIn("Pagine del progetto", page)

    def test_local_error_messages(self):
        self.assertIn("cartella di progetto", self.cli("history", status=2).stderr.decode())
        err = self.cli("record", data=b"not an event", status=2)
        self.assertIn("un solo evento JSON", err.stderr.decode())
        self.assertNotIn(b"not an event", err.stderr)
        self.assertFalse(self.home.exists())

    def test_record_id_stays_the_same(self):
        garden = "example/agent.py"
        if (ROOT / garden).is_file():
            def record(lang):
                return json.loads(self.cli(lang=lang, script=garden).stdout)
        else:
            data = json.dumps(dict(id="azione-1", agent="Prova", action="Verifica",
                                   outcome="done", detail="OK")).encode()
            def record(lang):
                return json.loads(self.cli("record", lang=lang, data=data).stdout)
        before = record("en")
        self.assertEqual(record("it"), before)
        self.assertEqual(json.loads(self.cli("history").stdout), [before])
        self.assertEqual(before["status"], "local")
        self.assertIn("Solo in locale", (self.home / "wiki.html").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()

import os
import tempfile

# Cache serveur dans un dossier temporaire, avant l'import de l'application
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="getbook-test-")

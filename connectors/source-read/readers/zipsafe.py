# Archives zip (XLSX, ODS, KMZ) lues sans se laisser piéger.
#
# Une archive zip se lit par la fin (répertoire central) : il faut un fichier qu'on peut parcourir. Une source lue
# en flux (adresse, fichier envoyé) est d'abord copiée sur le disque de l'étape (1 Gio au plus, 512 Mio pour un
# échantillon), puis effacée. Un fichier d'étape précédente est lu en place.
#
# Protection contre les archives piégées (« zip bomb ») :
#   - 10 000 entrées au plus ;
#   - un membre lu : 1 Gio décompressé au plus, taux de compression 200 au plus (un tableur réel est entre 5 et 50) ;
#   - toutes les entrées ensemble : 4 Gio décompressés au plus ;
#   - la taille annoncée n'est pas crue : les octets réellement décompressés sont comptés pendant la lecture ;
#   - membres chiffrés refusés.

import os
import tempfile
import zipfile

from .base import Failure

MAX_ENTRIES = 10000
MAX_MEMBER_BYTES = 1 << 30
MAX_TOTAL_BYTES = 4 << 30
MAX_RATIO = 200
SMALL_MEMBER = 1 << 20  # en dessous, le taux n'est pas jugé (un petit fichier très répétitif est normal)


class Counted:
    """Lecture d'un membre, octets comptés : au-delà de `limit`, Failure."""

    def __init__(self, handle, limit, label):
        self.handle = handle
        self.limit = limit
        self.label = label
        self.read_bytes = 0

    def read(self, n=-1):
        data = self.handle.read(n)
        self.read_bytes += len(data)
        if self.read_bytes > self.limit:
            raise Failure("Archive refusée : %s se décompresse au-delà de %d Mio (archive piégée ?)." % (self.label, self.limit >> 20))
        return data

    def close(self):
        self.handle.close()


class SafeZip:
    def __init__(self, path, label):
        self.label = label
        try:
            self.zip = zipfile.ZipFile(path)
        except zipfile.BadZipFile:
            raise Failure("%s illisible : ce n'est pas une archive zip valide." % label) from None
        except OSError as error:
            raise Failure("%s illisible : %s." % (label, error)) from None
        infos = self.zip.infolist()
        if len(infos) > MAX_ENTRIES:
            raise Failure("Archive refusée : %d entrées (%d au plus)." % (len(infos), MAX_ENTRIES))
        total = sum(i.file_size for i in infos)
        if total > MAX_TOTAL_BYTES:
            raise Failure("Archive refusée : %d Mio une fois décompressée (%d Mio au plus, archive piégée ?)." % (total >> 20, MAX_TOTAL_BYTES >> 20))
        self.infos = {i.filename: i for i in infos}

    def names(self):
        return list(self.infos)

    def has(self, name):
        return name in self.infos

    def find(self, name):
        """Nom d'un membre, à la casse près (certains producteurs écrivent « Xl/Workbook.xml »)."""
        if name in self.infos:
            return name
        lowered = name.lower()
        for candidate in self.infos:
            if candidate.lower() == lowered:
                return candidate
        return None

    def open(self, name):
        real = self.find(name)
        if real is None:
            raise Failure("%s illisible : partie « %s » absente de l'archive." % (self.label, name))
        info = self.infos[real]
        if info.flag_bits & 0x1:
            raise Failure("%s refusé : archive chiffrée (protégée par un mot de passe)." % self.label)
        if info.file_size > MAX_MEMBER_BYTES:
            raise Failure("Archive refusée : « %s » fait %d Mio décompressé (%d Mio au plus)." % (real, info.file_size >> 20, MAX_MEMBER_BYTES >> 20))
        if info.file_size > SMALL_MEMBER and info.compress_size and info.file_size / info.compress_size > MAX_RATIO:
            raise Failure("Archive refusée : « %s » est compressé %d fois (%d au plus) — archive piégée ?" % (real, info.file_size // max(1, info.compress_size), MAX_RATIO))
        try:
            handle = self.zip.open(info)
        except (zipfile.BadZipFile, NotImplementedError, RuntimeError) as error:
            raise Failure("%s illisible : %s." % (self.label, error)) from None
        # La taille annoncée peut mentir : les octets réellement décompressés sont bornés aussi
        limit = min(MAX_MEMBER_BYTES, max(info.file_size, SMALL_MEMBER) * 2 if info.compress_size else MAX_MEMBER_BYTES)
        return Counted(handle, limit, "« %s »" % real)

    def read_small(self, name, limit=64 << 20):
        handle = self.open(name)
        try:
            data = handle.read(limit + 1)
        finally:
            handle.close()
        if len(data) > limit:
            raise Failure("%s : « %s » dépasse %d Mio." % (self.label, name, limit >> 20))
        return data

    def close(self):
        self.zip.close()


def open_zip(src, ctx, label):
    """L'archive de la source : en place pour un fichier d'étape, sinon copiée sur le disque (bornée). Rend
    (SafeZip, nettoyage)."""
    path = getattr(src, "path", None)
    if path and not src.compressed:
        return SafeZip(path, label), lambda: None
    limit = ctx.spool_limit
    folder = ctx.workdir if os.path.isdir(ctx.workdir) else tempfile.gettempdir()
    handle = tempfile.NamedTemporaryFile(prefix="source-read-", suffix=".zip", dir=folder, delete=False)
    written = 0
    try:
        stream = src.binary()
        while True:
            chunk = stream.read(1 << 20)
            if not chunk:
                break
            written += len(chunk)
            if written > limit:
                raise Failure("%s trop gros : plus de %d Mio (une archive se copie sur le disque de l'étape avant d'être lue)." % (label, limit >> 20))
            handle.write(chunk)
        handle.close()
    except BaseException:
        handle.close()
        _remove(handle.name)
        raise
    ctx.info("%s copié sur le disque de l'étape (%.1f Mio)" % (label, written / 1048576))
    archive = SafeZip(handle.name, label)

    def cleanup():
        archive.close()
        _remove(handle.name)

    return archive, cleanup


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


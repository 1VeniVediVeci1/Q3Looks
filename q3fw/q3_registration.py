"""App-side identity for one approved camera. No Bluetooth or Wi-Fi keys are saved here."""
import json
import os
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID


REGISTRATION = Path(os.environ['LOCALAPPDATA']) / 'Q3Looks' / 'camera.json'


class PairingIssue(RuntimeError):
    """A user decision is needed; never forget a device on connection failure."""
    def __init__(self, message, *, readd_target=None, resume_target=None, repair_target=None):
        super().__init__(message)
        self.readd_target = readd_target
        self.resume_target = resume_target
        self.repair_target = repair_target


@dataclass(frozen=True, repr=False)
class PairedEndpoint:
    """Selection for a single authorization attempt, not a saved client identity."""
    device_id: str
    kind: int

    def matches(self, info):
        return info.id == self.device_id and info.kind == self.kind


@dataclass(frozen=True, repr=False)
class Registration(PairedEndpoint):
    client_id: UUID
    pending_approval: bool = False

    @classmethod
    def load(cls):
        try:
            data = json.loads(REGISTRATION.read_text(encoding='utf-8'))
            return cls(data['device_id'], data['kind'], UUID(str(data['client_id'])),
                       pending_approval=data.get('pending_approval', False))
        except FileNotFoundError:
            return None
        except (KeyError, ValueError, TypeError, OSError) as exc:
            raise RuntimeError('无法读取 Q3 Looks 的相机登记记录，未发起配对。') from exc

    def save(self):
        data = {'device_id': self.device_id, 'kind': self.kind, 'client_id': str(self.client_id)}
        if self.pending_approval:
            # Re-pairing can reuse the Windows endpoint ID before a new approval.
            data['pending_approval'] = True
        path = REGISTRATION
        tmp = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=path.parent, delete=False, mode='w', encoding='utf-8') as f:
                tmp = Path(f.name)
                json.dump(data, f)
            tmp.replace(path)
        except OSError as exc:
            if self.pending_approval:
                raise RuntimeError('无法将原登记标为待授权，未发起新配对。请检查本机存储。') from exc
            raise RuntimeError('已收到机身许可，但未能保存 Q3 Looks 登记记录。请检查本机存储。') from exc
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)

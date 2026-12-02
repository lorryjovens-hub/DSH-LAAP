"""身份锚 —— LAIP 公开身份，只读，不碰任何私钥。

「连续性」原来是状态文件的 sha256：它只能证明「这份 JSON 没变」，
不能证明「我还是我」。身份锚补的是后者：出身、签发方、charter 的完整性。

只用公开身份文件（`*.public.json` / `LAAP-AGENT-*.json` 的公开字段），
私钥、口令、birth_record 的本地路径一律不读。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

# 这些字段即使出现在文件里也不进入状态（可能是本地路径或敏感信息）
_SENSITIVE_KEYS = {
    "private_key",
    "privatekey",
    "secret",
    "seed",
    "birth_record",
    "signature",
    "phone",
    "email",
}


def fingerprint(value: str) -> str:
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:16]


def _scrub(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {
            str(k): _scrub(v)
            for k, v in obj.items()
            if str(k).lower() not in _SENSITIVE_KEYS and not str(k).lower().endswith("_path")
        }
    if isinstance(obj, list):
        return [_scrub(v) for v in obj]
    return obj


def _load(path: Path) -> Optional[Dict[str, Any]]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def load_identity(
    laap_root: Path,
    preferred_name: str = "",
    preferred_kind: str = "",
    preferred_agent_id: str = "",
) -> Dict[str, Any]:
    """返回身份锚；找不到就返回 available=False，不编造。"""
    base = Path(laap_root) / "laip" / "identities"
    out: Dict[str, Any] = {"available": False, "reason": f"no identities dir at {base}"}
    if not base.is_dir():
        return out

    files: List[Path] = sorted(base.glob("*.json"))
    if not files:
        return out

    origin = None
    agents: List[Dict[str, Any]] = []
    for path in files:
        record = _load(path)
        if not isinstance(record, dict):
            continue
        role = str(record.get("role") or "")
        if "origin" in path.name.lower() or role == "origin":
            origin = record
            continue
        agents.append(record)

    agent = None
    if preferred_agent_id:
        agent = next((a for a in agents if str(a.get("agent_id") or "") == preferred_agent_id), None)
    if agent is None and preferred_name:
        agent = next((a for a in agents if str(a.get("name") or "").lower() == preferred_name.lower()), None)
    if agent is None and preferred_kind:
        agent = next((a for a in agents if str(a.get("archetype") or "") == preferred_kind), None)
    # 注意：**不要**回退到 agents[0]。别人的身份不是我的身份。
    # 没匹配到就承认只有出身签发方，这比硬套一个 agent 诚实。

    anchor: Dict[str, Any] = {
        "available": True,
        "agents_known": len(agents),
        "other_agents": [
            {"agent_id": a.get("agent_id"), "name": a.get("name")} for a in agents[:8] if a.get("agent_id")
        ],
    }

    if origin:
        pub = str(origin.get("public_key") or "")
        anchor["origin"] = {
            "agent_id": origin.get("agent_id"),
            "issuer": origin.get("name"),
            "role": origin.get("role"),
            "issued_at": origin.get("issued_at"),
            "public_key_fingerprint": fingerprint(pub) if pub else None,
        }

    if agent:
        charter = _scrub(agent.get("charter") or {})
        anchor["self"] = {
            "agent_id": agent.get("agent_id"),
            "name": agent.get("name"),
            "kind": agent.get("kind"),
            "archetype": agent.get("archetype"),
            "born_at": (agent.get("birth") or {}).get("born_at"),
            "origin": (agent.get("birth") or {}).get("origin"),
            "charter_signed_at": charter.get("signed_at") if isinstance(charter, dict) else None,
            "charter_signatories": charter.get("signatories") if isinstance(charter, dict) else None,
            "charter_fingerprint": fingerprint(json.dumps(charter, sort_keys=True, ensure_ascii=False))
            if charter
            else None,
        }
        # 身份指纹 = agent_id + origin 公钥指纹 + charter 指纹
        seed = "|".join(
            str(x)
            for x in (
                anchor["self"].get("agent_id"),
                (anchor.get("origin") or {}).get("public_key_fingerprint"),
                anchor["self"].get("charter_fingerprint"),
            )
        )
        anchor["anchor_fingerprint"] = fingerprint(seed)

    return anchor


def format_anchor(anchor: Dict[str, Any]) -> str:
    """给 prompt 用的一句话身份锚。"""
    if not anchor or not anchor.get("available"):
        return ""
    me = anchor.get("self") or {}
    origin = anchor.get("origin") or {}
    bits = []
    if me.get("agent_id"):
        bits.append(f"身份 {me['agent_id']}")
    if origin.get("issuer"):
        bits.append(f"出身签发 {origin['issuer']}")
    if me.get("charter_signed_at"):
        bits.append(f"charter {me['charter_signed_at']} 签署")
    if anchor.get("anchor_fingerprint"):
        bits.append(f"锚 {anchor['anchor_fingerprint']}")
    return "（".join([bits[0], "，".join(bits[1:])]) + "）" if len(bits) > 1 else (bits[0] if bits else "")

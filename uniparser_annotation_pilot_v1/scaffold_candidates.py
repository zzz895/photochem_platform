"""Assemble review-only candidates using explicit mapped attachment points."""

import copy

PROMPT = """
另返回顶层 scaffold_candidates 数组，专用于公共骨架与R基生成候选反应物。
每个对象格式：{"task_index":0,"record_index":0,"component_index":0,
"core_smiles":"CO[*:1]","substituents":{"1":"[*:1]C"},
"source_ids":["obj_1"],"attachment_evidence":"明确说明公共骨架、连接位点和该编号的R值依据",
"unresolved":[]}。索引为返回tasks/records/components数组的零起始位置。
仅为明确对应的真实实验生成，不做R表的笛卡尔积，不添加虚构实验。
骨架与每个取代基以相同编号的[*:1]、[*:2]表示连接点；每个点必须是一个单键末端。
substituents键等于骨架连接点编号，每个片段仅有一个同号连接点。R=H用字符串"H"。
依据原文的公共反应物骨架和R表分解；不能仅凭产物逆推反应物。
若n明确代表重复链，可先展开成有限片段SMILES，attachment_evidence写明n值和具体链段；不明确则不猜，写入unresolved。
不要对环闭合、双键连接点或未确认立体构型强行拼接。无法确定的结构也可提交候选计划，unresolved说明原因。
相同结构出现在不同实验时各自引用，保持实验条件与产率不变。
该component原smiles未知时留空，程序生成后再填；已有完整SMILES保留，程序不会覆盖。
公共骨架及R值必须提供实际source_ids与连接解释；程序校验只判断可拼接，不代表化学已审核。
"""


def assemble(core, substituents):
    from rdkit import Chem

    mol = Chem.MolFromSmiles(core)
    if mol is None:
        raise ValueError("公共骨架SMILES无法解析")

    def sites(m):
        result = {}
        for a in m.GetAtoms():
            if a.GetAtomicNum() != 0:
                continue
            label = str(a.GetAtomMapNum())
            if label == "0" or label in result or a.GetDegree() != 1:
                raise ValueError("连接点必须为唯一编号的单邻接dummy atom")
            b = a.GetBonds()[0]
            if b.GetBondType() != Chem.BondType.SINGLE:
                raise ValueError("本版只支持单键连接点")
            neighbor = a.GetNeighbors()[0]
            if neighbor.GetAtomicNum() == 0:
                raise ValueError("连接点不能直接连接另一个连接点")
            if neighbor.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED:
                raise ValueError("连接点邻接手性中心，需人工确认立体化学")
            result[label] = (a.GetIdx(), neighbor.GetIdx())
        return result

    original = sites(mol)
    if not original or set(original) != set(substituents):
        raise ValueError("骨架连接点与R映射必须一一对应")
    for label, fragment in substituents.items():
        dummy, neighbor = sites(mol)[label]
        if fragment == "H":
            frag = Chem.MolFromSmiles("[H]", sanitize=False)
            attachment, remove = 0, []
        else:
            frag = Chem.MolFromSmiles(fragment)
            if frag is None:
                raise ValueError("R片段无法解析")
            fs = sites(frag)
            if set(fs) != {label}:
                raise ValueError("R片段须包含唯一同号连接点")
            fd, attachment = fs[label]
            remove = [mol.GetNumAtoms() + fd]
        offset = mol.GetNumAtoms()
        edit = Chem.RWMol(Chem.CombineMols(mol, frag))
        edit.AddBond(neighbor, offset + attachment, Chem.BondType.SINGLE)
        for idx in sorted([dummy] + remove, reverse=True):
            edit.RemoveAtom(idx)
        mol = edit.GetMol()
        Chem.SanitizeMol(mol)
    if any(a.GetAtomicNum() == 0 for a in mol.GetAtoms()):
        raise ValueError("仍存在未展开连接点")
    for atom in mol.GetAtoms():
        atom.SetAtomMapNum(0)
    mol = Chem.RemoveHs(mol)
    return Chem.MolToSmiles(mol, isomericSmiles=True)


def apply_candidates(parsed, known_sources):
    reports = []
    plans = parsed.get("scaffold_candidates", [])
    if not isinstance(plans, list):
        return [{"status": "unresolved", "reason": "scaffold_candidates不是数组"}]
    seen = set()
    for plan in plans:
        report = {"plan": copy.deepcopy(plan), "status": "unresolved"}
        reports.append(report)
        try:
            if not isinstance(plan, dict):
                raise ValueError("候选计划不是对象")
            indices = tuple(
                plan[k] for k in ("task_index", "record_index", "component_index")
            )
            if any(type(i) is not int or i < 0 for i in indices):
                raise ValueError("索引须为非负整数")
            if indices in seen:
                raise ValueError("同一组件有多个候选，不自动覆盖")
            seen.add(indices)
            ti, ri, ci = indices
            component = parsed["tasks"][ti]["records"][ri]["components"][ci]
            if component.get("role") != "reactant":
                raise ValueError("本版仅生成反应物候选")
            ids = plan.get("source_ids", [])
            if (
                not isinstance(ids, list)
                or not ids
                or any(not isinstance(i, str) or i not in known_sources for i in ids)
            ):
                raise ValueError("缺少有效来源ID")
            if not plan.get("attachment_evidence") or plan.get("unresolved"):
                raise ValueError("连接解释缺失或存在未解决歧义，保留计划供人工核对")
            candidate = assemble(plan["core_smiles"], plan["substituents"])
            report["candidate_smiles"] = candidate
            report["status"] = "candidate_needs_review"
            if component.get("smiles"):
                report["applied"] = False
                report["reason"] = "已有结构保留；候选供对照"
            else:
                component["smiles"] = candidate
                component["correction_note"] = (
                    (component.get("correction_note") or "")
                    + "；程序按公共骨架/R表生成候选，待人工核对；来源："
                    + ",".join(ids)
                )
                report["applied"] = True
        except Exception as exc:
            report["reason"] = str(exc)
    return reports

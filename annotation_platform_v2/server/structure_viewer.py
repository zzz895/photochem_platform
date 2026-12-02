"""Display-only conformers; never changes annotation records."""

from flask import request, jsonify
from rdkit import Chem
from rdkit.Chem import AllChem


def install(ns):
    app, auth = ns["app"], ns["auth"]

    @app.post("/api/structures/conformer")
    @auth()
    def conformer(user):
        text = str((request.get_json(silent=True) or {}).get("smiles", ""))
        if len(text) > 4000:
            return jsonify(error="结构过大"), 400
        mol = Chem.MolFromSmiles(text)
        if mol is None or mol.GetNumAtoms() == 0:
            return jsonify(error="SMILES 无效"), 400
        if mol.GetNumAtoms() > 100:
            return jsonify(error="三维预览限100个重原子，请选择单个分子"), 400
        if len(Chem.GetMolFrags(mol)) != 1:
            return (
                jsonify(error="盐或多片段结构请使用二维核对；不生成任意的片段空间排列"),
                400,
            )
        stereo = Chem.FindPotentialStereo(mol)
        unknown = sum(str(x.specified) == "Unspecified" for x in stereo)
        if unknown:
            return (
                jsonify(
                    error="含未指定立体化学，暂不生成三维以免误导。请根据原文确认手性/E-Z；不能确认则保留二维。"
                ),
                400,
            )
        try:
            mol = Chem.AddHs(mol)
            params = AllChem.ETKDGv3()
            params.randomSeed = 42
            params.maxIterations = 200
            params.numThreads = 1
            if AllChem.EmbedMolecule(mol, params) != 0:
                raise ValueError("三维嵌入失败，请使用二维核对")
            method = "ETKDG"
            status = None
            if AllChem.MMFFHasAllMoleculeParams(mol):
                status = AllChem.MMFFOptimizeMolecule(mol, maxIters=200)
                method += " + MMFF94"
            elif AllChem.UFFHasAllMoleculeParams(mol):
                status = AllChem.UFFOptimizeMolecule(mol, maxIters=200)
                method += " + UFF"
            pos = mol.GetConformer()
            return jsonify(
                atoms=[
                    dict(
                        element=a.GetSymbol(), xyz=list(pos.GetAtomPosition(a.GetIdx()))
                    )
                    for a in mol.GetAtoms()
                ],
                bonds=[
                    [b.GetBeginAtomIdx(), b.GetEndAtomIdx(), b.GetBondTypeAsDouble()]
                    for b in mol.GetBonds()
                ],
                method=method,
                converged=status == 0,
                note="生成构象仅用于结构核对，不是实验构象或激发态结构。"
                + ("优化未收敛/未优化。" if status != 0 else ""),
            )
        except Exception as e:
            return jsonify(error=str(e)), 400

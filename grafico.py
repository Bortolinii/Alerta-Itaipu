"""
Histórico de cotas e gráfico do Rio Paraná (Estação Ponte da Amizade).

historico.csv  -> data;hora;cota   (ex.: 11/12/2026;15:00;112,66)
grafico.png    -> cotas medidas + previsão do último boletim + tabela da previsão
"""
import csv
import hashlib
import os
from datetime import datetime

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.gridspec import GridSpec

ARQ_HIST = os.environ.get("ARQUIVO_HISTORICO", "historico.csv")
ARQ_GRAF = os.environ.get("ARQUIVO_GRAFICO", "grafico.png")
MAX_LEITURAS = int(os.environ.get("GRAFICO_MAX_LEITURAS", "70"))  # leituras mostradas

MESES = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]
FAIXAS = [  # limites do boletim Itaipu (cota na Ponte da Amizade)
    (105.99, "Sem inundações"),
    (107.99, "Próximo a inundações"),
    (117.99, "Primeiras inundações"),
    (128.99, "Inundações moderadas"),
    (float("inf"), "Inundações severas"),
]

AZUL, AZUL_ESC, VERMELHO, LARANJA, CINZA = "#2A78D6", "#0C447C", "#D03B3B", "#EB6834", "#888780"


def br(v):
    return f"{v:.2f}".replace(".", ",")


def estado_da_cota(c):
    for limite, nome in FAIXAS:
        if round(c, 2) <= limite:
            return nome


# ------------------------------------------------------------------ histórico
def ler_historico():
    pontos = []
    try:
        with open(ARQ_HIST, encoding="utf-8") as f:
            for lin in csv.reader(f, delimiter=";"):
                if not lin or lin[0].strip().lower() == "data":
                    continue
                dt = datetime.strptime(f"{lin[0].strip()} {lin[1].strip()}", "%d/%m/%Y %H:%M")
                pontos.append((dt, float(lin[2].strip().replace(",", "."))))
    except FileNotFoundError:
        pass
    return sorted(set(pontos))


def salvar_historico(pontos):
    with open(ARQ_HIST, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["data", "hora", "cota"])
        for dt, c in sorted(set(pontos)):
            w.writerow([dt.strftime("%d/%m/%Y"), dt.strftime("%H:%M"), br(c)])


def hash_historico():
    try:
        with open(ARQ_HIST, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except FileNotFoundError:
        return None


def registrar(dados):
    """Acrescenta a leitura do boletim ao histórico. Retorna True se for nova."""
    if not (dados.get("emissao") and dados.get("hora") and dados.get("cota") is not None):
        return False
    dt = datetime.strptime(f"{dados['emissao']} {dados['hora']}", "%d.%m.%Y %H:%M")
    pontos = ler_historico()
    if any(p[0] == dt for p in pontos):
        return False
    pontos.append((dt, dados["cota"]))
    salvar_historico(pontos)
    return True


# ------------------------------------------------------------------ gráfico
def _periodo(d1, d2):
    if d1.year == d2.year:
        m1, m2 = MESES[d1.month - 1], MESES[d2.month - 1]
        return f"{m1}/{d1.year}" if m1 == m2 else f"{m1}–{m2}/{d2.year}"
    return f"{MESES[d1.month - 1]}/{d1.year}–{MESES[d2.month - 1]}/{d2.year}"


def gerar(dados, cota_alerta=115.0):
    """Desenha o gráfico com o histórico + a previsão de `dados`. Retorna o caminho do PNG."""
    pontos = ler_historico()[-MAX_LEITURAS:]
    if not pontos:
        return None
    prev = dados.get("previsao") or []
    ano = int(dados["emissao"][-4:]) if dados.get("emissao") else pontos[-1][0].year

    lab = [dt.strftime("%d/%m ") + f"{dt.hour}h" for dt, _ in pontos]
    v = [c for _, c in pontos]
    flab = [f"{p['data']} prev" for p in prev]
    fmax = [p["max"] for p in prev]
    n = len(v)
    allx = lab + flab

    fig = plt.figure(figsize=(13, 8.6 if prev else 6.8), dpi=160)
    gs = GridSpec(2 if prev else 1, 1, height_ratios=[3.2, 1] if prev else [1], hspace=0.42)
    ax = fig.add_subplot(gs[0])

    todos = v + fmax + [cota_alerta]
    y0, y1 = min(todos) - 2.0, max(todos) + 3.5

    if y0 < 110 < y1 and abs(cota_alerta - 110) > 0.5:
        ax.axhline(110, color=CINZA, ls=":", lw=1.5)
        ax.text(0.2, 109.6, "110 m", color=CINZA, fontsize=8)
    ax.axhline(cota_alerta, color=VERMELHO, ls="--", lw=2,
               label=f"Inundação da obra ({br(cota_alerta).rstrip('0').rstrip(',')} m)")
    ax.text(0.2, cota_alerta + 0.25, f"{br(cota_alerta)} m – inundação da obra",
            color=VERMELHO, fontsize=9, fontweight="bold")

    ax.plot(range(n), v, color=AZUL, lw=2.4, marker="o", ms=4.5, label="Cota medida")
    if prev:
        ax.plot(range(n - 1, n + len(prev)), [v[-1]] + fmax, color=AZUL_ESC, lw=2.4,
                ls=(0, (5, 3)), marker="o", ms=6, label="Previsão Itaipu (máx. do dia)")
        for i, m in enumerate(fmax):
            ax.annotate(br(m), (n + i, m), xytext=(-20, 6), textcoords="offset points",
                        ha="center", fontsize=9, color=AZUL_ESC, fontweight="bold")
        ax.axvspan(n - 0.5, n + len(prev) - 0.5, color=AZUL_ESC, alpha=0.06)
        ax.text(n + (len(prev) - 1) / 2, y0 + 0.4, "Previsão", ha="center",
                color=AZUL_ESC, fontsize=10, fontweight="bold")

    # pico do período e última leitura
    p = max(range(n), key=lambda i: v[i])
    if p != n - 1:
        ax.plot(p, v[p], "o", ms=12, color=LARANJA, mec="white", mew=2, zorder=5,
                label=f"Pico {br(v[p])} m")
        ax.annotate(f"Pico: {br(v[p])} m\n{lab[p]}", (p, v[p]), xytext=(0, 16),
                    textcoords="offset points", ha="center", fontsize=10, fontweight="bold")
    ax.annotate(br(v[-1]), (n - 1, v[-1]), xytext=(-4, -20), textcoords="offset points",
                ha="center", fontsize=9, color=AZUL, fontweight="bold")

    # rótulos do eixo x (afina quando há muitas leituras)
    passo = max(1, len(lab) // 45)
    rotulos = [t if (i % passo == 0 or i >= n - 1) else "" for i, t in enumerate(lab)] + flab
    ax.set_xticks(range(len(allx)))
    ax.set_xticklabels(rotulos, rotation=60, ha="right", fontsize=8)

    ax.set_ylim(y0, y1)
    ax.set_ylabel("Cota (m acima do nível do mar)", fontsize=10)
    ax.grid(axis="y", color="#E1E0D9")
    ax.spines[["top", "right"]].set_visible(False)
    fim = pontos[-1][0]
    if prev:
        fim = datetime.strptime(f"{prev[-1]['data']}/{ano}", "%d/%m/%Y")
    ax.set_title(f"Cota do Rio Paraná – Estação Ponte da Amizade ({_periodo(pontos[0][0], fim)})",
                 fontsize=14, fontweight="bold", loc="left")
    ax.legend(loc="upper right", bbox_to_anchor=(0.99, 0.99), fontsize=9, frameon=True,
              framealpha=0.95, edgecolor="#E1E0D9", ncol=2)

    # tabela da previsão
    if prev:
        t = fig.add_subplot(gs[1])
        t.axis("off")
        t.set_title(f"Previsão Itaipu – boletim de {dados['emissao'].replace('.', '/')}",
                    fontsize=12, fontweight="bold", loc="left")
        cols = ["Data", "Máx. (m)", "Mín. (m)", "Variação (m)", f"Dif. p/ {br(cota_alerta)} m*", "Estado"]
        rows, cores = [], []
        for q in prev:
            dif = q["max"] - cota_alerta
            sinal = "+" if dif >= 0 else "−"
            rows.append([f"{q['data']}/{ano}", br(q["max"]), br(q["min"]), br(q["max"] - q["min"]),
                         f"{sinal}{br(abs(dif))} m", estado_da_cota(q["max"])])
            cores.append(VERMELHO if dif >= 0 else ("#B26B00" if dif > -1 else "#1B8A3A"))
        tb = t.table(cellText=rows, colLabels=cols, loc="upper center", cellLoc="center",
                     colWidths=[.14, .12, .12, .13, .16, .22])
        tb.auto_set_font_size(False)
        tb.set_fontsize(10)
        tb.scale(1, 1.7)
        for (r, c), cell in tb.get_celld().items():
            cell.set_edgecolor("#D9D9D9")
            if r == 0:
                cell.set_facecolor(AZUL_ESC)
                cell.set_text_props(color="white", fontweight="bold")
            else:
                if c == 1:
                    cell.set_text_props(color=AZUL_ESC, fontweight="bold")
                if c == 4:
                    cell.set_text_props(color=cores[r - 1], fontweight="bold")
                if c == 5:
                    cell.set_facecolor("#F5C342")
                    cell.set_text_props(fontweight="bold")
        t.text(0, -0.05, "* Calculado pela cota máxima do dia. Fonte: Boletins Hidrológicos "
               "Itaipu Binacional – Estação Ponte da Amizade.", fontsize=8.5, color="#808080",
               transform=t.transAxes)

    fig.savefig(ARQ_GRAF, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return ARQ_GRAF

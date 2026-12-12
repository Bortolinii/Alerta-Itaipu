#!/usr/bin/env python3
"""
Monitor do boletim hidrológico da Itaipu.

Baixa o PDF do boletim, compara com a última versão vista e, quando muda,
envia o arquivo pelo Telegram.

Variáveis de ambiente:
  TELEGRAM_TOKEN    token do bot (do @BotFather)
  TELEGRAM_CHAT_ID  id do chat; vários separados por vírgula
  ARQUIVO_ESTADO    opcional, padrão "estado.json"
  COTA_ALERTA       opcional, padrão 115 (m na Ponte da Amizade) — destaca na mensagem

Uso:
  python monitor_boletim.py                 verifica uma vez (GitHub Actions / Agendador)
  python monitor_boletim.py --loop 10       verifica a cada 10 min sem parar (no PC)
  python monitor_boletim.py --descobrir-chat  mostra o chat_id de quem mandou mensagem ao bot
  python monitor_boletim.py --teste         envia o boletim atual agora, mesmo sem mudança
"""
import argparse
import hashlib
import io
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

try:
    import grafico  # opcional: precisa de matplotlib
except Exception as _e:  # noqa: N816
    grafico = None
    print(f"Gráfico desativado: {_e}")

URL_BOLETIM = "https://www.itaipu.gov.br/energia/hidrologia/boletim"
FUSO = ZoneInfo("America/Sao_Paulo")
ARQUIVO_ESTADO = os.environ.get("ARQUIVO_ESTADO", "estado.json")
HORAS_SEM_BOLETIM_PARA_AVISAR = 30
COTA_ALERTA = float(os.environ.get("COTA_ALERTA", "115").replace(",", "."))
HEADERS = {"User-Agent": "Mozilla/5.0 (monitor do boletim hidrologico)"}


def agora():
    return datetime.now(FUSO)


# ---------------------------------------------------------------- estado
def ler_estado():
    try:
        with open(ARQUIVO_ESTADO, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def salvar_estado(estado):
    with open(ARQUIVO_ESTADO, "w", encoding="utf-8") as f:
        json.dump(estado, f, ensure_ascii=False, indent=2)
        f.write("\n")


# ---------------------------------------------------------------- boletim
def _com_download(url):
    """Acrescenta download=1 ao link do SharePoint (força o arquivo em vez do visualizador)."""
    from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

    p = urlsplit(url)
    q = [(k, v) for k, v in parse_qsl(p.query) if k.lower() != "download"] + [("download", "1")]
    return urlunsplit((p.scheme, p.netloc, p.path, urlencode(q), p.fragment))


def baixar_boletim():
    s = requests.Session()
    s.headers.update(HEADERS)

    # 1) O link da Itaipu redireciona para um compartilhamento do SharePoint.
    r = s.get(URL_BOLETIM, timeout=60, allow_redirects=True)
    r.raise_for_status()
    if r.content.startswith(b"%PDF"):
        return r.content
    tentativas = [f"link original -> {r.url} ({r.headers.get('content-type')})"]

    # 2) Pede o mesmo link do SharePoint com download=1.
    r2 = s.get(_com_download(r.url), timeout=60, allow_redirects=True)
    if r2.ok and r2.content.startswith(b"%PDF"):
        return r2.content
    tentativas.append(f"download=1 -> {r2.status_code} ({r2.headers.get('content-type')})")

    # 3) Procura o endereço de download dentro da página do visualizador.
    for pagina in (r.text, r2.text if r2.ok else ""):
        m = re.search(r'"(?:\.|@microsoft\.graph\.)?downloadUrl"\s*:\s*"([^"]+)"', pagina)
        if m:
            link = m[1].encode().decode("unicode_escape").replace("\\/", "/")
            r3 = s.get(link, timeout=60, allow_redirects=True)
            if r3.ok and r3.content.startswith(b"%PDF"):
                return r3.content
            tentativas.append(f"downloadUrl -> {r3.status_code} ({r3.headers.get('content-type')})")
            break

    raise RuntimeError("a resposta não é um PDF. Tentativas: " + " | ".join(tentativas))


def extrair_texto(pdf):
    try:
        from pypdf import PdfReader

        leitor = PdfReader(io.BytesIO(pdf))
        return "\n".join((p.extract_text() or "") for p in leitor.pages)
    except Exception:
        return ""


def _num(s):
    return float(s.replace(",", "."))


def ler_dados(texto):
    """Extrai os dados principais do boletim. Campos não encontrados ficam None."""
    t = re.sub(r"\s+", " ", texto)
    dados = {"emissao": None, "hora": None, "cota": None, "estado": None, "previsao": []}

    m = re.search(r"Data de emiss[ãa]o:\s*(\d{2}\.\d{2}\.\d{4})", t)
    if m:
        dados["emissao"] = m[1]
    m = re.search(r"Amizade\s+(\d{1,2}:\d{2})\s+(\d{2,3},\d{2})", t)
    if m:
        dados["hora"], dados["cota"] = m[1], _num(m[2])
    m = re.search(r"O Estado atual .*? é ([A-ZÀ-Ú ]+?)\s*,", t)
    if m:
        dados["estado"] = m[1].strip()

    # O boletim repete cada valor (espanhol/português): "Máx. 113,15 Máx. 113,15"
    maximas = re.findall(r"Máx\.\s*(\d{2,3},\d{2})", t)[::2]
    minimas = re.findall(r"Mín\.\s*(\d{2,3},\d{2})", t)[::2]
    if dados["emissao"] and maximas and len(maximas) == len(minimas):
        d0 = datetime.strptime(dados["emissao"], "%d.%m.%Y")
        for i, (mx, mn) in enumerate(zip(maximas, minimas)):
            dados["previsao"].append(
                {"data": (d0 + timedelta(days=i)).strftime("%d/%m"), "max": _num(mx), "min": _num(mn)}
            )
    return dados


def fmt(v):
    return f"{v:.2f}".replace(".", ",")


def resumo(dados, cota_alerta):
    """Texto da mensagem do Telegram."""
    linhas = []
    picos = [p["max"] for p in dados["previsao"]] + ([dados["cota"]] if dados["cota"] else [])
    if picos and max(picos) >= cota_alerta:
        linhas.append(f"🔴 PREVISÃO ACIMA DE {fmt(cota_alerta)} m")
    if dados["emissao"]:
        linhas.append(f"Boletim de {dados['emissao'].replace('.', '/')}")
    if dados["cota"] is not None:
        linhas.append(f"Ponte da Amizade: {fmt(dados['cota'])} m às {dados['hora']}")
    if dados["estado"]:
        linhas.append(f"Estado: {dados['estado'].capitalize()}")
    if dados["previsao"]:
        linhas.append("Previsão (mín – máx):")
        for p in dados["previsao"]:
            marca = "  ⚠️" if p["max"] >= cota_alerta else ""
            linhas.append(f"• {p['data']}: {fmt(p['min'])} – {fmt(p['max'])} m{marca}")
    return "\n".join(linhas)


def assinatura(pdf, dados, texto):
    """Usa data de emissão + hora + cotas lidas; se a leitura falhar,
    compara o texto inteiro (ou os bytes, se não houver texto)."""
    if dados["emissao"] and dados["cota"] is not None:
        base = json.dumps([dados["emissao"], dados["hora"], dados["cota"], dados["previsao"]])
        return hashlib.sha256(base.encode()).hexdigest()
    texto = re.sub(r"\s+", " ", texto).strip()
    base = texto.encode("utf-8") if len(texto) > 50 else pdf
    return hashlib.sha256(base).hexdigest()


# ---------------------------------------------------------------- telegram
def credenciais():
    token = os.environ.get("TELEGRAM_TOKEN", "").strip()
    chats = [c.strip() for c in os.environ.get("TELEGRAM_CHAT_ID", "").split(",") if c.strip()]
    if not token:
        sys.exit("Defina a variável TELEGRAM_TOKEN.")
    return token, chats


def telegram(token, metodo, **kwargs):
    r = requests.post(f"https://api.telegram.org/bot{token}/{metodo}", timeout=60, **kwargs)
    if not r.ok:
        raise RuntimeError(f"Telegram {metodo}: {r.status_code} {r.text}")
    return r.json()


def enviar_pdf(token, chats, pdf, legenda):
    nome = f"Boletim hidrologico Itaipu {agora():%Y-%m-%d %Hh%M}.pdf"
    for chat in chats:
        telegram(
            token,
            "sendDocument",
            data={"chat_id": chat, "caption": legenda},
            files={"document": (nome, pdf, "application/pdf")},
        )


def enviar_foto(token, chats, imagem, legenda):
    for chat in chats:
        telegram(
            token,
            "sendPhoto",
            data={"chat_id": chat, "caption": legenda},
            files={"photo": ("grafico.png", imagem, "image/png")},
        )


def atualizar_grafico(token, chats, estado, dados, legenda, registrar=False):
    """Registra a leitura no histórico, redesenha o gráfico e envia. Nunca derruba o monitor."""
    if not grafico:
        return
    try:
        if registrar:
            grafico.registrar(dados)
        caminho = grafico.gerar(dados, COTA_ALERTA)
        if caminho:
            with open(caminho, "rb") as f:
                enviar_foto(token, chats, f.read(), legenda)
        estado["hist_hash"] = grafico.hash_historico()
    except Exception as e:
        print(f"Gráfico não gerado: {e}")


def enviar_texto(token, chats, texto):
    for chat in chats:
        telegram(token, "sendMessage", data={"chat_id": chat, "text": texto})


def descobrir_chat(token):
    dados = telegram(token, "getUpdates")
    vistos = {}
    for upd in dados.get("result", []):
        msg = upd.get("message") or upd.get("channel_post") or {}
        chat = msg.get("chat")
        if chat:
            nome = chat.get("title") or " ".join(
                filter(None, [chat.get("first_name"), chat.get("last_name")])
            )
            vistos[chat["id"]] = nome
    if not vistos:
        print("Nenhuma mensagem encontrada. Mande um 'oi' para o bot no Telegram e rode de novo.")
    for cid, nome in vistos.items():
        print(f"chat_id: {cid}   ({nome})")


# ---------------------------------------------------------------- verificação
def verificar(token, chats, forcar=False):
    estado = ler_estado()
    momento = agora()

    try:
        pdf = baixar_boletim()
    except Exception as e:
        print(f"[{momento:%d/%m %H:%M}] Falha ao baixar o boletim: {e}")
        pdf = None

    if pdf is not None:
        texto = extrair_texto(pdf)
        dados = ler_dados(texto)
        sig = assinatura(pdf, dados, texto)
        if forcar or sig != estado.get("assinatura"):
            primeira_vez = "assinatura" not in estado
            cabecalho = resumo(dados, COTA_ALERTA) or "Boletim hidrológico da Itaipu"
            legenda = (
                cabecalho
                + ("\n(envio de teste)" if forcar else "")
                + f"\nDetectado em {momento:%d/%m %H:%M}"
            )
            if primeira_vez and not forcar:
                legenda += "\n(primeira verificação: monitor ativo)"
            enviar_pdf(token, chats, pdf, legenda)
            if sig != estado.get("assinatura"):
                estado.update(assinatura=sig, detectado_em=momento.isoformat(),
                              aviso_atraso=False, ultimo_dados=dados)
            atualizar_grafico(token, chats, estado, dados, "Gráfico atualizado", registrar=True)
            salvar_estado(estado)
            print(f"[{momento:%d/%m %H:%M}] Boletim enviado.")
            return
        print(f"[{momento:%d/%m %H:%M}] Sem novidade.")

    # Se o historico.csv foi editado à mão (ex.: leituras antigas incluídas),
    # redesenha e envia o gráfico mesmo sem boletim novo.
    if grafico and estado.get("ultimo_dados") and grafico.hash_historico() != estado.get("hist_hash"):
        atualizar_grafico(token, chats, estado, estado["ultimo_dados"],
                          "Gráfico atualizado (histórico editado)")
        salvar_estado(estado)

    # Aviso único se ficar muito tempo sem boletim novo (site fora do ar,
    # link mudou, acesso bloqueado...). Só grava estado quando avisa.
    detectado = estado.get("detectado_em")
    if detectado and not estado.get("aviso_atraso"):
        atraso = momento - datetime.fromisoformat(detectado)
        if atraso > timedelta(hours=HORAS_SEM_BOLETIM_PARA_AVISAR):
            horas = int(atraso.total_seconds() // 3600)
            motivo = "não consegui baixar o PDF" if pdf is None else "o PDF não mudou"
            enviar_texto(
                token,
                chats,
                f"⚠️ Nenhum boletim novo da Itaipu há {horas} h ({motivo}). "
                f"Vale conferir o site: {URL_BOLETIM}",
            )
            estado["aviso_atraso"] = True
            salvar_estado(estado)


def main():
    p = argparse.ArgumentParser(description="Monitor do boletim hidrológico da Itaipu")
    p.add_argument("--loop", type=float, metavar="MIN", help="repetir a cada MIN minutos")
    p.add_argument("--descobrir-chat", action="store_true", help="mostrar chat_id")
    p.add_argument("--teste", action="store_true", help="enviar o boletim atual agora")
    args = p.parse_args()

    token, chats = credenciais()
    if args.descobrir_chat:
        descobrir_chat(token)
        return
    if not chats:
        sys.exit("Defina a variável TELEGRAM_CHAT_ID (use --descobrir-chat para achar).")

    if args.loop:
        while True:
            try:
                verificar(token, chats)
            except Exception as e:
                print(f"Erro: {e}")
            time.sleep(args.loop * 60)
    else:
        verificar(token, chats, forcar=args.teste)


if __name__ == "__main__":
    main()

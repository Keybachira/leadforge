# leadforge — mini-Explee para Angola

Google Maps → IA qualifica e escreve → WhatsApp assistido → funil que aprende.

## Instalar
    pip install -r requirements.txt
    copy .env.example .env      # preenche as keys e a tua OFFER

Google: cria projecto no Google Cloud, activa **Places API (New)**, cria uma API key (e restringe-a).
Define um limite de gasto no painel de cada fornecedor.

## Usar
    python leadforge.py collect "clínicas" "Benguela" --sem-site
    python leadforge.py qualify
    python leadforge.py send --max 20
    python leadforge.py mark 12 respondeu      # novo|enviado|respondeu|reuniao|ganho|perdido|descartado
    python leadforge.py stats
    python leadforge.py export

## Regras de ouro
- 1 nicho + 1 cidade de cada vez. Compara no `stats`.
- Número de WhatsApp dedicado, aquecido uma semana antes.
- O `send` é assistido de propósito: tu carregas em enviar (sem risco de ban em massa).
- Limite diário por defeito: 25.
- Dá sempre forma de recusar ("se não for relevante, diga-me e não volto a escrever").

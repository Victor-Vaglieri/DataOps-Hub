# Datasets de Exemplo — DataOps Hub

Esta pasta contém datasets CSV de referência utilizados para validar contratos de ingestão, regras de qualidade (Pandera) e fluxo de quarentena do DataOps Hub.

## Arquivos Disponíveis

- **`orders_valid.csv`**: 10 pedidos válidos aderentes ao contrato esperado (`order_id` único, `customer_email` válido, `amount > 0`, `currency` ISO suportada, `status` permitido e `order_date` ISO-8601).
- **`orders_with_errors.csv`**: 10 registros mistos contendo violações propositais para exercitar quarentena e alertas (`PARTIAL_SUCCESS` / `FAILED`):
  - E-mail malformado (`ORD-2002`)
  - Valor monetário negativo (`ORD-2003`)
  - Moeda fora do domínio permitido (`ORD-2004`)
  - Campo obrigatório nulo (`ORD-2005`)
  - Tipo numérico inválido (`ORD-2006`)
  - Status desconhecido (`ORD-2007`)
  - Timestamp inválido (`ORD-2008`)
  - Chave primária duplicada (`ORD-2001`)

> **Nota de Slice**: no Slice 1 estes datasets servem como especificação de referência e base documental para o seed determinístico. O upload interativo de CSV e a validação em tempo de execução via Pandas + Pandera serão habilitados nos Slices 2 e 3.

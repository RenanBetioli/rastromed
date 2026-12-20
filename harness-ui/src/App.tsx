import {useEffect, useRef, useState} from 'react';
import {VStack, HStack} from '@astryxdesign/core/Layout';
import {Text, Heading} from '@astryxdesign/core/Text';
import {Card} from '@astryxdesign/core/Card';
import {Button} from '@astryxdesign/core/Button';
import {Badge} from '@astryxdesign/core/Badge';
import type {BadgeProps} from '@astryxdesign/core/Badge';
import {Grid} from '@astryxdesign/core/Grid';
import {Table, proportional, pixel} from '@astryxdesign/core/Table';
import type {TableColumn} from '@astryxdesign/core/Table';
import {ProgressBar} from '@astryxdesign/core/ProgressBar';
import {Divider} from '@astryxdesign/core/Divider';
import {Link} from '@astryxdesign/core/Link';
import {Banner} from '@astryxdesign/core/Banner';
import {CheckboxList, CheckboxListItem} from '@astryxdesign/core/CheckboxList';
import {Slider} from '@astryxdesign/core/Slider';
import {Selector} from '@astryxdesign/core/Selector';

// ============= TYPES =============

type PolicyKind = 'policy' | 'baseline' | 'heuristic' | 'oracle';

type PolicyMetrics = {
  recovered_cents: number;
  recovery_fraction: number;
  flagged_accounts: number;
  true_positives: number;
  flagged_precision: number;
  flagged_recall: number;
  ni_issued: number;
  ni_accepted: number;
  runtime_ms: number;
};

type LeaderRow = Record<string, unknown> & {
  rank: number;
  policy: string;
  label: string;
  kind: PolicyKind;
  deployable: boolean;
  description: string;
  cases: number;
  mean_recovery_fraction: number;
  pooled_recovery_fraction: number;
  min_recovery_fraction: number;
  max_recovery_fraction: number;
  mean_flagged_precision: number;
  mean_flagged_recall: number;
  mean_ni_issued: number;
  mean_runtime_ms: number;
};

type CaseRow = Record<string, unknown> & {
  name: string;
  template: string;
  seed: number;
  scenario_sha256: string;
  contested_cents: number;
  fraud_accounts: number;
  policies: Record<string, PolicyMetrics>;
};

type TemplateRow = {
  cases: number;
  [policy: string]: number | {mean_recovery_fraction: number; mean_flagged_precision: number; mean_flagged_recall: number};
};

type PolicyInfo = Record<string, unknown> & {
  policy: string;
  label: string;
  kind: PolicyKind;
  deployable: boolean;
  description: string;
};

type Report = {
  meta: {
    harness: string;
    harness_version: string;
    bench: string;
    synthetic: boolean;
    disclaimer: string;
    cases_sha256: string;
    params: Record<string, number>;
    policies: PolicyInfo[];
  };
  suite: {
    name: string;
    cases: number;
    accounts: number;
    transactions: number;
    fraud_accounts: number;
    fraud_edges: number;
    contested_cents: number;
  };
  leaderboard: LeaderRow[];
  by_template: Record<string, TemplateRow>;
  cases: CaseRow[];
};

// ============= CONSTANTS =============

const DEFAULT_POLICIES = ['rastromed', 'first_receiver', 'risk_only', 'greedy'];
const EDITABLE = [
  'tx_notify_min_score',
  'max_transactions',
  'top_k_paths',
  'case_notify_min_expected_cents',
] as const;
type ParamKey = (typeof EDITABLE)[number];
type ParamsState = Record<ParamKey, number>;

const DEFAULT_PARAMS: ParamsState = {
  tx_notify_min_score: 40,
  max_transactions: 12,
  top_k_paths: 6,
  case_notify_min_expected_cents: 5000,
};

const SHORT: Record<string, string> = {
  rastromed: 'RastroMED',
  first_receiver: 'MED 1.0',
  risk_only: 'Só risco',
  greedy: 'Guloso',
  oracle_topk: 'Oráculo',
};

const TEMPLATE_LABEL: Record<string, string> = {
  chain: 'Cadeia',
  fanout: 'Leque',
  fast_cashout: 'Saque rápido',
  mixed: 'Misto',
  pulverization: 'Pulverização',
};

const KIND_BADGE: Record<PolicyKind, {label: string; variant: BadgeProps['variant']}> = {
  policy: {label: 'política', variant: 'success'},
  baseline: {label: 'baseline', variant: 'neutral'},
  heuristic: {label: 'heurística', variant: 'info'},
  oracle: {label: 'oráculo · não implantável', variant: 'warning'},
};

// ============= FORMAT =============

const nf = (value: number, digits = 1) =>
  value.toLocaleString('pt-BR', {minimumFractionDigits: digits, maximumFractionDigits: digits});

const pct = (value: number, digits = 1) => `${nf(value * 100, digits)}%`;
const points = (value: number, digits = 1) => `${nf(value * 100, digits)} pp`;
const brl = (cents: number, digits = 0) =>
  (cents / 100).toLocaleString('pt-BR', {style: 'currency', currency: 'BRL', maximumFractionDigits: digits});

function paramsEqual(a: ParamsState, b: ParamsState): boolean {
  return EDITABLE.every(key => a[key] === b[key]);
}

function policiesEqual(a: string[], b: string[]): boolean {
  return a.length === b.length && [...a].sort().every((name, index) => name === [...b].sort()[index]);
}

async function requestReport(policies: string[], params: ParamsState): Promise<Report> {
  const token = document.querySelector('meta[name="rastromed-token"]')?.getAttribute('content') ?? '';
  const response = await fetch('/api/harness/run', {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-Rastromed-Token': token},
    body: JSON.stringify({policies, params}),
  });
  if (!response.ok) {
    let detail = `HTTP ${response.status}`;
    try {
      const payload = (await response.json()) as {error?: string};
      if (payload.error) detail = `${detail} · ${payload.error}`;
    } catch {
      // keep the status line
    }
    throw new Error(detail);
  }
  const payload = (await response.json()) as {report?: Report};
  if (!payload.report) throw new Error('resposta sem relatório');
  return payload.report;
}

// ============= PAGE =============

export default function App() {
  const [report, setReport] = useState<Report | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<string[]>(DEFAULT_POLICIES);
  const [params, setParams] = useState<ParamsState>(DEFAULT_PARAMS);
  const [applied, setApplied] = useState<{policies: string[]; params: ParamsState}>({
    policies: DEFAULT_POLICIES,
    params: DEFAULT_PARAMS,
  });
  const [caseName, setCaseName] = useState<string | null>(null);
  const inFlight = useRef(false);

  async function runHarness(nextPolicies: string[], nextParams: ParamsState) {
    if (inFlight.current) return;
    inFlight.current = true;
    setLoading(true);
    setError(null);
    try {
      const next = await requestReport(nextPolicies, nextParams);
      setReport(next);
      setApplied({policies: [...nextPolicies], params: nextParams});
      setCaseName(current =>
        current && next.cases.some(item => item.name === current)
          ? current
          : (next.cases[0]?.name ?? null),
      );
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'erro desconhecido');
    } finally {
      inFlight.current = false;
      setLoading(false);
    }
  }

  useEffect(() => {
    void runHarness(DEFAULT_POLICIES, DEFAULT_PARAMS);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const dirty = !policiesEqual(selected, applied.policies) || !paramsEqual(params, applied.params);

  const setParam = (key: ParamKey, value: number) =>
    setParams(current => ({...current, [key]: value}));

  return (
    <VStack className="page" gap={8}>
      <header>
        <HStack hAlign="between" vAlign="start" gap={4} wrap="wrap">
          <VStack gap={3}>
            <Text type="supporting" weight="semibold" color="accent" className="eyebrow">
              RastroMED · harness de políticas
            </Text>
            <Heading level={1} type="display-2">
              Compare políticas de recuperação.
            </Heading>
            <Text type="large" color="secondary" className="lead">
              O mesmo simulador, os mesmos casos sintéticos: só a política muda. O RastroMED disputa
              com um baseline estilo MED 1.0, heurísticas de score e de saldo — e um oráculo que vê os
              rótulos, como referência — não como política possível.
            </Text>
          </VStack>
          <VStack gap={2} hAlign="end" className="hero-side">
            <HStack gap={2} wrap="wrap" hAlign="end">
              <Badge label="dados sintéticos" variant="neutral" />
              <Badge label="bench-v1" variant="orange" />
            </HStack>
            <HStack gap={2} wrap="wrap" hAlign="end">
              <Button label="Abrir explorador" variant="secondary" size="sm" href="/" />
              <Button
                label="Repositório"
                variant="secondary"
                size="sm"
                href="https://github.com/RenanBetioli/rastromed"
                target="_blank"
                rel="noopener noreferrer"
              />
            </HStack>
          </VStack>
        </HStack>
      </header>

      <Divider />

      {error ? (
        <Banner
          status="error"
          title="Não foi possível rodar o harness"
          description={`${error} — confira se o servidor local ainda está de pé.`}
        />
      ) : null}

      <section>
        <Card padding={5}>
          <VStack gap={4}>
            <VStack gap={1}>
              <Heading level={2} accessibilityLevel={2}>
                Montar a comparação
              </Heading>
              <Text type="supporting" color="secondary">
                Escolha quais políticas entram na corrida. Os limiares valem só para o RastroMED;
                as outras políticas os ignoram.
              </Text>
            </VStack>
            <Grid columns={{minWidth: 300, max: 2, repeat: 'fit'}} gap={6}>
              <VStack gap={2}>
                <Text type="label" weight="semibold">
                  Políticas em comparação
                </Text>
                <CheckboxList
                  label="Políticas em comparação"
                  isLabelHidden
                  density="compact"
                  value={selected}
                  onChange={values => setSelected(values)}
                  status={
                    selected.length === 0
                      ? {type: 'error', message: 'Escolha ao menos uma política.'}
                      : undefined
                  }
                >
                  <CheckboxListItem
                    value="rastromed"
                    label="RastroMED"
                    description={<Text type="body" size="sm" color="secondary">Política automática: risco + prioridade de caminhos + limiares.</Text>}
                  />
                  <CheckboxListItem
                    value="first_receiver"
                    label="MED 1.0 (primeiro recebedor)"
                    description={<Text type="body" size="sm" color="secondary">Baseline: NI só na transação raiz.</Text>}
                  />
                  <CheckboxListItem
                    value="risk_only"
                    label="Só risco (top-N por score)"
                    description={<Text type="body" size="sm" color="secondary">Notifica os candidatos de maior score, sem caminho contínuo.</Text>}
                  />
                  <CheckboxListItem
                    value="greedy"
                    label="Guloso por saldo"
                    description={<Text type="body" size="sm" color="secondary">Notifica quem tem mais saldo bloqueável, ignorando risco.</Text>}
                  />
                  <CheckboxListItem
                    value="oracle_topk"
                    label="Oráculo (vê os rótulos)"
                    description={<Text type="body" size="sm" color="secondary">Referência não implantável: conhece os rótulos, mas joga com o mesmo orçamento de NIs.</Text>}
                  />
                </CheckboxList>
              </VStack>

              <VStack gap={4}>
                <VStack gap={1}>
                  <Text type="label" weight="semibold">
                    Limiares do RastroMED
                  </Text>
                  {!selected.includes('rastromed') ? (
                    <Text type="supporting" color="accent">
                      Marque o RastroMED para editar estes limiares.
                    </Text>
                  ) : null}
                </VStack>
                <Slider
                  label="Score mínimo de notificação"
                  value={params.tx_notify_min_score}
                  onChange={(value: number | [number, number]) => setParam('tx_notify_min_score', value as number)}
                  min={0}
                  max={100}
                  step={1}
                  valueDisplay="text"
                  formatValue={(value: number) => `${value} pts`}
                  isDisabled={!selected.includes('rastromed')}
                />
                <Slider
                  label="NIs adicionais (máx.)"
                  value={params.max_transactions}
                  onChange={(value: number | [number, number]) => setParam('max_transactions', value as number)}
                  min={1}
                  max={30}
                  step={1}
                  valueDisplay="text"
                  isDisabled={!selected.includes('rastromed')}
                />
                <Slider
                  label="Caminhos priorizados (top-k)"
                  value={params.top_k_paths}
                  onChange={(value: number | [number, number]) => setParam('top_k_paths', value as number)}
                  min={1}
                  max={12}
                  step={1}
                  valueDisplay="text"
                  isDisabled={!selected.includes('rastromed')}
                />
                <Slider
                  label="Esperado mínimo do caso"
                  value={params.case_notify_min_expected_cents}
                  onChange={(value: number | [number, number]) => setParam('case_notify_min_expected_cents', value as number)}
                  min={0}
                  max={20000}
                  step={500}
                  valueDisplay="text"
                  formatValue={(value: number) => brl(value)}
                  isDisabled={!selected.includes('rastromed')}
                />
              </VStack>
            </Grid>

            <Divider />

            <HStack gap={3} vAlign="center" wrap="wrap">
              <Button
                label="Rodar harness"
                variant="primary"
                isLoading={loading}
                isDisabled={selected.length === 0}
                onClick={() => void runHarness(selected, params)}
              />
              <Button
                label="Restaurar padrões"
                variant="ghost"
                isDisabled={loading}
                onClick={() => {
                  setSelected(DEFAULT_POLICIES);
                  setParams(DEFAULT_PARAMS);
                }}
              />
              <Text
                type="supporting"
                color={dirty ? 'accent' : 'secondary'}
                weight={dirty ? 'semibold' : 'normal'}
              >
                {dirty ? 'Alterações ainda não aplicadas ao relatório.' : 'Relatório em dia com a seleção.'}
              </Text>
            </HStack>
          </VStack>
        </Card>
      </section>

      {report ? <ReportBody report={report} caseName={caseName} onCaseChange={setCaseName} /> : null}

      {!report && loading ? (
        <Card padding={5}>
          <VStack gap={3}>
            <Heading level={2} accessibilityLevel={2}>
              Rodando o harness…
            </Heading>
            <Text color="secondary">
              Gerando os casos sintéticos do bench-v1 e simulando cada política selecionada.
            </Text>
          </VStack>
        </Card>
      ) : null}
    </VStack>
  );
}

// ============= REPORT BODY =============

function ReportBody({
  report,
  caseName,
  onCaseChange,
}: {
  report: Report;
  caseName: string | null;
  onCaseChange: (name: string) => void;
}) {
  const order = report.leaderboard.map(row => row.policy);
  const deployable = report.leaderboard.filter(row => row.deployable);
  const best = deployable[0] ?? report.leaderboard[0];
  const baseline = report.leaderboard.find(row => row.policy === 'first_receiver');
  const delta = baseline ? best.mean_recovery_fraction - baseline.mean_recovery_fraction : null;
  const focused = report.cases.find(item => item.name === caseName) ?? report.cases[0] ?? null;

  const leaderColumns: TableColumn<LeaderRow>[] = [
    {
      key: 'rank',
      header: '#',
      width: pixel(48),
      align: 'center',
      renderCell: row => (
        <Text type="supporting" color="secondary" hasTabularNumbers>
          {row.rank}
        </Text>
      ),
    },
    {
      key: 'label',
      header: 'Política',
      width: proportional(2, {minWidth: 220}),
      renderCell: row => (
        <VStack gap={0.5}>
          <HStack gap={2} vAlign="center" wrap="wrap">
            <Text weight="semibold">{row.label}</Text>
            <Badge label={KIND_BADGE[row.kind].label} variant={KIND_BADGE[row.kind].variant} />
          </HStack>
          <Text type="body" size="sm" color="secondary">
            {row.description}
          </Text>
        </VStack>
      ),
    },
    {
      key: 'mean_recovery_fraction',
      header: 'Recuperação média',
      width: proportional(1, {minWidth: 160}),
      renderCell: row => (
        <VStack gap={1} className="bar-cell">
          <Text weight="semibold" hasTabularNumbers>
            {pct(row.mean_recovery_fraction)}
          </Text>
          <ProgressBar
            label={`${row.label}: recuperação média`}
            value={row.mean_recovery_fraction * 100}
            max={100}
            isLabelHidden
            variant={row.policy === 'rastromed' ? 'accent' : 'neutral'}
          />
        </VStack>
      ),
    },
    {
      key: 'pooled_recovery_fraction',
      header: 'Pooled',
      width: pixel(96),
      align: 'end',
      renderCell: row => (
        <Text justify="end" hasTabularNumbers>{pct(row.pooled_recovery_fraction)}</Text>
      ),
    },
    {
      key: 'mean_flagged_precision',
      header: 'Precisão',
      width: pixel(96),
      align: 'end',
      renderCell: row => (
        <Text justify="end" hasTabularNumbers>{pct(row.mean_flagged_precision)}</Text>
      ),
    },
    {
      key: 'mean_flagged_recall',
      header: 'Recall',
      width: pixel(88),
      align: 'end',
      renderCell: row => (
        <Text justify="end" hasTabularNumbers>{pct(row.mean_flagged_recall)}</Text>
      ),
    },
    {
      key: 'mean_ni_issued',
      header: 'NIs / caso',
      width: pixel(96),
      align: 'end',
      renderCell: row => (
        <Text justify="end" hasTabularNumbers>{nf(row.mean_ni_issued, 2)}</Text>
      ),
    },
    {
      key: 'mean_runtime_ms',
      header: 'Tempo',
      width: pixel(92),
      align: 'end',
      renderCell: row => (
        <Text type="supporting" color="secondary" justify="end" hasTabularNumbers>
          {nf(row.mean_runtime_ms, 2)} ms
        </Text>
      ),
    },
  ];

  return (
    <>
      <section>
        <Grid columns={{minWidth: 220, max: 4, repeat: 'fit'}} gap={4}>
          <KpiTile
            eyebrow="Melhor política implantável"
            value={pct(best.mean_recovery_fraction, 2)}
            detail={`${best.label} · pooled ${pct(best.pooled_recovery_fraction, 2)}`}
          />
          <KpiTile
            eyebrow="Ganho sobre o baseline"
            value={delta === null ? '—' : `${delta >= 0 ? '+' : ''}${points(delta, 2)}`}
            detail={
              baseline
                ? `${best.label} ${pct(best.mean_recovery_fraction, 2)} vs MED 1.0 ${pct(baseline.mean_recovery_fraction, 2)}`
                : 'Selecione o baseline para comparar'
            }
          />
          <KpiTile
            eyebrow="Notificações por caso"
            value={nf(best.mean_ni_issued, 2)}
            detail={`${best.label} · precisão ${pct(best.mean_flagged_precision)} · recall ${pct(best.mean_flagged_recall)}`}
          />
          <KpiTile
            eyebrow="Base de avaliação"
            value={`${report.suite.cases} casos`}
            detail={`${brl(report.suite.contested_cents)} contestados · ${report.suite.accounts} contas`}
          />
        </Grid>
      </section>

      <section>
        <Card padding={5}>
          <VStack gap={4}>
            <VStack gap={1}>
              <Heading level={2} accessibilityLevel={2}>
                Ranking
              </Heading>
              <Text type="supporting" color="secondary">
                Ordenado por recuperação média sobre os {report.suite.cases} casos do {report.meta.bench}.
                Pooled soma o dinheiro recuperado e divide pelo contestado total.
              </Text>
            </VStack>
            <Table<LeaderRow>
              data={report.leaderboard}
              columns={leaderColumns}
              idKey="policy"
              density="compact"
              dividers="rows"
            />
          </VStack>
        </Card>
      </section>

      <section>
        <Card padding={5}>
          <VStack gap={4}>
            <VStack gap={1}>
              <Heading level={2} accessibilityLevel={2}>
                Por tipo de caso
              </Heading>
              <Text type="supporting" color="secondary">
                Recuperação média em cada template do gerador sintético. O oráculo, quando
                selecionado, é uma referência com rótulos: respeita o mesmo orçamento e não é um teto
                estrito.
              </Text>
            </VStack>
            <Grid columns={{minWidth: 260, max: 3, repeat: 'fit'}} gap={4}>
              {Object.entries(report.by_template).map(([template, row]) => (
                <Card key={template} padding={4} variant="muted">
                  <VStack gap={3}>
                    <HStack hAlign="between" vAlign="center" gap={2}>
                      <VStack gap={0}>
                        <Text weight="semibold">{TEMPLATE_LABEL[template] ?? template}</Text>
                        <Text type="code" color="secondary">
                          {template}
                        </Text>
                      </VStack>
                      <Text type="supporting" color="secondary">
                        {row.cases} {row.cases === 1 ? 'caso' : 'casos'}
                      </Text>
                    </HStack>
                    <VStack gap={2}>
                      {order.map(policy => {
                        const entry = row[policy];
                        if (typeof entry === 'number') return null;
                        return (
                          <ProgressBar
                            key={policy}
                            label={SHORT[policy] ?? policy}
                            value={entry.mean_recovery_fraction * 100}
                            max={100}
                            hasValueLabel
                            formatValueLabel={value => pct(value / 100)}
                            variant={policy === 'rastromed' ? 'accent' : 'neutral'}
                          />
                        );
                      })}
                    </VStack>
                  </VStack>
                </Card>
              ))}
            </Grid>
          </VStack>
        </Card>
      </section>

      <section>
        <Card padding={5}>
          <VStack gap={4}>
            <VStack gap={1}>
              <Heading level={2} accessibilityLevel={2}>
                Casos do {report.meta.bench}
              </Heading>
              <Text type="supporting" color="secondary">
                Recuperação por caso e por política. Tudo sintético e determinístico: mesma seed,
                mesmo resultado.
              </Text>
            </VStack>
            <Table<CaseRow>
              data={report.cases}
              idKey="name"
              density="compact"
              dividers="rows"
              columns={[
                {
                  key: 'name',
                  header: 'Caso',
                  width: proportional(1, {minWidth: 130}),
                  renderCell: row => <Text weight="medium">{row.name}</Text>,
                },
                {
                  key: 'template',
                  header: 'Tipo',
                  width: pixel(130),
                  renderCell: row => (
                    <Text type="supporting">
                      {TEMPLATE_LABEL[row.template] ?? row.template}
                    </Text>
                  ),
                },
                {
                  key: 'seed',
                  header: 'Seed',
                  width: pixel(72),
                  align: 'end',
                  renderCell: row => (
                    <Text type="supporting" justify="end" hasTabularNumbers>
                      {row.seed}
                    </Text>
                  ),
                },
                {
                  key: 'contested_cents',
                  header: 'Contestado',
                  width: pixel(116),
                  align: 'end',
                  renderCell: row => (
                    <Text justify="end" hasTabularNumbers>{brl(row.contested_cents)}</Text>
                  ),
                },
                ...order.map(policy => ({
                  key: `policy-${policy}`,
                  header: SHORT[policy] ?? policy,
                  width: pixel(112),
                  align: 'end' as const,
                  renderCell: (row: CaseRow) => (
                    <Text
                      justify="end"
                      hasTabularNumbers
                      weight={policy === 'rastromed' ? 'semibold' : 'normal'}
                    >
                      {pct(row.policies[policy].recovery_fraction)}
                    </Text>
                  ),
                })),
              ]}
            />
          </VStack>
        </Card>
      </section>

      {focused ? (
        <section>
          <Card padding={5}>
            <VStack gap={4}>
              <VStack gap={1}>
                <Heading level={2} accessibilityLevel={2}>
                  Caso em foco
                </Heading>
                <Text type="supporting" color="secondary">
                  Abra um caso para ver dinheiro, NIs e acertos de cada política.
                </Text>
              </VStack>
              <Selector
                label="Caso"
                options={report.cases.map(item => ({
                  value: item.name,
                  label: `${item.name} · ${TEMPLATE_LABEL[item.template] ?? item.template}`,
                }))}
                value={focused.name}
                onChange={value => {
                  if (value) onCaseChange(value);
                }}
              />
              <HStack gap={4} wrap="wrap">
                <MetaItem label="Template" value={TEMPLATE_LABEL[focused.template] ?? focused.template} />
                <MetaItem label="Seed" value={String(focused.seed)} />
                <MetaItem label="Contestado" value={brl(focused.contested_cents)} />
                <MetaItem label="Contas fraudulentas" value={String(focused.fraud_accounts)} />
                <MetaItem label="SHA-256" value={`${focused.scenario_sha256.slice(0, 16)}…`} />
              </HStack>
              <Divider />
              <Table<MetricRow>
                data={order.map(policy => {
                  const metrics = focused.policies[policy];
                  return {
                    policy,
                    label: report.leaderboard.find(row => row.policy === policy)?.label ?? policy,
                    recovered: `${brl(metrics.recovered_cents)} · ${pct(metrics.recovery_fraction)}`,
                    nis: `${metrics.ni_accepted}/${metrics.ni_issued}`,
                    precision: pct(metrics.flagged_precision),
                    recall: pct(metrics.flagged_recall),
                    runtime: nf(metrics.runtime_ms, 2),
                  };
                })}
                idKey="policy"
                density="compact"
                dividers="rows"
                columns={[
                  {
                    key: 'label',
                    header: 'Política',
                    width: proportional(2, {minWidth: 180}),
                    renderCell: row => (
                      <Text weight={row.policy === 'rastromed' ? 'semibold' : 'normal'}>
                        {row.label}
                      </Text>
                    ),
                  },
                  {
                    key: 'recovered',
                    header: 'Recuperado',
                    width: proportional(1, {minWidth: 150}),
                    align: 'end',
                    renderCell: row => <Text justify="end" hasTabularNumbers>{row.recovered}</Text>,
                  },
                  {
                    key: 'nis',
                    header: 'NIs aceitas/emitidas',
                    width: pixel(150),
                    align: 'end',
                    renderCell: row => <Text justify="end" hasTabularNumbers>{row.nis}</Text>,
                  },
                  {
                    key: 'precision',
                    header: 'Precisão',
                    width: pixel(96),
                    align: 'end',
                    renderCell: row => <Text justify="end" hasTabularNumbers>{row.precision}</Text>,
                  },
                  {
                    key: 'recall',
                    header: 'Recall',
                    width: pixel(96),
                    align: 'end',
                    renderCell: row => <Text justify="end" hasTabularNumbers>{row.recall}</Text>,
                  },
                  {
                    key: 'runtime',
                    header: 'Tempo (ms)',
                    width: pixel(96),
                    align: 'end',
                    renderCell: row => (
                      <Text type="supporting" color="secondary" justify="end" hasTabularNumbers>
                        {row.runtime}
                      </Text>
                    ),
                  },
                ]}
              />
            </VStack>
          </Card>
        </section>
      ) : null}

      <footer>
        <VStack gap={3}>
          <Divider />
          <Text type="supporting" color="secondary" className="foot">
            <strong>Isto é um laboratório, não uma promessa.</strong> {report.meta.disclaimer} O
            RastroMED não é uma implementação fiel do MED 2.0 e não se conecta a DICT, Pix, PSP ou ao
            Banco Central.
          </Text>
          <HStack gap={4} wrap="wrap" vAlign="center">
            <Link href="https://github.com/RenanBetioli/rastromed">GitHub do projeto</Link>
            <Link href="https://github.com/RenanBetioli/rastromed#readme">README</Link>
            <Link href="/">Explorador local</Link>
            <Text type="supporting" color="secondary" className="mono">
              {report.meta.harness} v{report.meta.harness_version} · {report.meta.bench} · casos
              sha256 {report.meta.cases_sha256.slice(0, 12)}…
            </Text>
          </HStack>
        </VStack>
      </footer>
    </>
  );
}

function KpiTile({eyebrow, value, detail}: {eyebrow: string; value: string; detail: string}) {
  return (
    <Card padding={4}>
      <VStack gap={2}>
        <Text type="supporting" weight="semibold" color="secondary" className="eyebrow">
          {eyebrow}
        </Text>
        <Heading level={2} accessibilityLevel={3} type="display-3" className="kpi-value">
          {value}
        </Heading>
        <Text type="supporting" color="secondary">
          {detail}
        </Text>
      </VStack>
    </Card>
  );
}

function MetaItem({label, value}: {label: string; value: string}) {
  return (
    <VStack gap={0}>
      <Text type="supporting" color="secondary" className="eyebrow">
        {label}
      </Text>
      <Text type="body" hasTabularNumbers>
        {value}
      </Text>
    </VStack>
  );
}

type MetricRow = Record<string, unknown> & {
  policy: string;
  label: string;
  recovered: string;
  nis: string;
  precision: string;
  recall: string;
  runtime: string;
};

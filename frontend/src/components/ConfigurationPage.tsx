import { Bot, Gauge, Wrench } from 'lucide-react'
import { useRecord, type Snapshot } from '../useSnapshot'

interface Configuration {
  provider: string
  model: string | null
  slack: boolean
  slack_approval?: string
  daily: number
  history_days: number
  turns: number
  calls: number
  deadline: number
  tool_timeout: number
  tools: string[]
  settings_file?: boolean
}

function Setting({ label, value }: { label: string; value: string | number | boolean }) {
  return (
    <div>
      <dt>{label}</dt>
      <dd data-enabled={typeof value === 'boolean' ? value : undefined}>
        {typeof value === 'boolean' ? (value ? 'Enabled' : 'Disabled') : value}
      </dd>
    </div>
  )
}

const services: Record<string, string> = {
  jellyfin: 'Jellyfin',
  truenas: 'TrueNAS',
  hdhomerun: 'HDHomeRun',
  npm: 'Nginx Proxy Manager',
  grafana: 'Grafana',
  loki: 'Loki',
  cloudflared: 'Cloudflare Tunnel',
  calibre: 'Calibre-Web',
  pihole: 'Pi-hole',
  export: 'Ubuntu',
  xmltv: 'TrueNAS',
}

function Diagnostics({ tools }: { tools: string[] }) {
  const groups = new Map<string, string[]>()
  for (const tool of tools) {
    const key = tool.split('_')[1]
    const service = services[key] ?? 'Other'
    const items = groups.get(service) ?? []
    items.push(tool)
    groups.set(service, items)
  }
  return (
    <>
      <h3 className="my-4">Read-only diagnostics</h3>
      {Array.from(groups, ([service, items]) => (
        <details key={service}>
          <summary>
            {service} · {items.length} {items.length === 1 ? 'tool' : 'tools'}
          </summary>
          <ul>
            {items.map((name) => (
              <li key={name}>
                <code>{name}</code>
              </li>
            ))}
          </ul>
        </details>
      ))}
      {!tools.length && <p>No diagnostic tools registered.</p>}
    </>
  )
}

export function ConfigurationPage({ data }: { data: Snapshot }) {
  const { data: config, error } = useRecord<Configuration>('/api/configuration')
  if (error) return <p role="alert">Configuration unavailable. Retrying every 10 seconds.</p>
  if (!config) return <p role="status">Loading configuration…</p>
  return (
    <>
      <h1>Configuration</h1>
      <p className="mt-2">Read-only · Managed through the settings file and environment variables.</p>
      <div className="settings">
        <section className="panel">
          <h2>
            <Bot size={20} /> Agent runtime config
          </h2>
          <dl>
            <Setting label="Automatic investigations" value={data.auto} />
            <Setting
              label="Provider"
              value={config.provider === 'openai' ? 'OpenAI' : 'Anthropic'}
            />
            <Setting label="Model" value={config.model ?? 'Not configured'} />
            <Setting label="Slack notifications" value={config.slack} />
            <Setting label="Slack approval connection" value={config.slack_approval ?? 'Unknown'} />
            <Setting label="History retention" value={config.history_days + ' days'} />
            <Setting label="Settings file" value={config.settings_file ?? false} />
          </dl>
        </section>
        <section className="panel">
          <h2>
            <Gauge size={20} /> Execution limits
          </h2>
          <dl>
            <Setting label="Investigations per rolling 24 hours" value={config.daily} />
            <Setting label="Investigation timeout" value={config.deadline + ' s'} />
            <Setting label="Model turns per investigation" value={config.turns} />
            <Setting label="Tool calls per investigation" value={config.calls} />
            <Setting label="Tool timeout" value={config.tool_timeout + ' s'} />
          </dl>
        </section>
        <section className="panel toolset">
          <h2>
            <Wrench size={20} /> Agent toolset
          </h2>
          <p className="mb-4">
            Only automatic investigations of matching incidents can take these actions. Manual
            investigations are read-only.
          </p>
          <dl>
            <Setting label="Jellyfin guide refresh" value={data.guide_refresh} />
            <Setting label="TrueNAS · Selected VM startup" value={data.vm_start} />
            <Setting label="TrueNAS · Jellyfin redeploy" value={data.redeploy} />
          </dl>
          <small>
            Active or paused playback and DVR recordings in progress or starting within 30 minutes block redeployment.
          </small>
          <Diagnostics tools={config.tools} />
        </section>
      </div>
    </>
  )
}

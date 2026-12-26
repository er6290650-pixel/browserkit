import { defineTool } from '@deepseek-ai/dsh-tools'

export const name = 'fixture-hello'
export const inject = ['tools']

export function apply(ctx, config = {}) {
  // Deliberately noisy: CLI tests verify stdout stays valid JSON.
  console.log('[fixture-hello] applying with', JSON.stringify(config))
  ctx.tools.register(defineTool({
    name: 'fixture_echo',
    description: 'Echo text back together with the configured greeting.',
    parameters: {
      text: { type: 'string', description: 'Text to echo.' },
    },
    output: {
      schema: { type: 'json' },
      render: (_args, value) => [{ type: 'text', text: JSON.stringify(value) }],
    },
    async execute(args) {
      return { ok: true, greeting: config.greeting ?? 'hi', text: args.text ?? null }
    },
  }))
}
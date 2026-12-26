export const name = 'fixture-needs-service'
export const inject = ['tools', 'nonexistentHostService']

export function apply(ctx) {
  ctx.tools.register({
    name: 'fixture_never_registered',
    description: 'Never registered because a required service is missing.',
    parameters: { type: 'object', properties: {} },
    async execute() { return { ok: true } },
  })
}
export const DSH_RUNTIME_VERSION = '0.3.0-rc.5';
export const CORE_SERVICES = ['tools', 'systemPrompt', 'sessionProjections', 'logger'];
/** Human-readable list of service names provided by this headless host. */
export function describeHostServices(options) {
    const services = [...CORE_SERVICES];
    if (options.fs !== false)
        services.push('fs');
    if (options.web !== false)
        services.push('web');
    return services;
}

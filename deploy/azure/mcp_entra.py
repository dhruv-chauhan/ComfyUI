"""Create single-tenant registrations. Only resume objects recorded by this run."""
import argparse
import json
import logging
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from bootstrap import az


def graph(method, path, body):
    return az('rest', '--method', method, '--url', 'https://graph.microsoft.com/v1.0/' + path,
              '--body', json.dumps(body), '--headers', 'Content-Type=application/json')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', required=True)
    parser.add_argument('--tenant', required=True)
    parser.add_argument('--state', type=Path, required=True)
    args = parser.parse_args()
    url = urlsplit(args.url)
    if url.scheme != 'https' or not url.hostname or url.path != '/mcp' or url.query or url.fragment:
        parser.error('Use the canonical HTTPS /mcp URL')
    if az('account', 'show')['tenantId'] != args.tenant:
        parser.error('Wrong tenant')
    state = json.loads(args.state.read_text()) if args.state.exists() else {
        'tenant': args.tenant, 'url': args.url, 'scope': str(uuid.uuid4())}
    if (state['tenant'], state['url']) != (args.tenant, args.url):
        parser.error('State belongs to another tenant or endpoint')
    scope = {'id': state['scope'], 'value': 'mcp.access', 'type': 'Admin', 'isEnabled': True,
             'adminConsentDisplayName': 'Access the shared media studio',
             'adminConsentDescription': 'Access workflows, media and jobs with the signed-in user’s studio permissions.'}
    admin_scope = {**scope, 'id': state.setdefault('adminScope', str(uuid.uuid4())), 'value': 'governance.manage',
                   'adminConsentDisplayName': 'Manage shared studio governance',
                   'adminConsentDescription': 'Manage MCP policies and approve requests as the studio owner.'}
    args.state.write_text(json.dumps(state, indent=2))
    clients = {'codex': 'http://127.0.0.1/callback', 'claude': 'http://localhost:8765/callback',
               'transfer': 'http://localhost', 'admin': args.url.removesuffix('/mcp') + '/admin'}

    def permission(name):
        return state['adminScope'] if name == 'admin' else state['scope']

    for name in ['api', *clients]:
        title = 'comfyui-mcp-' + name
        if name not in state:
            if az('ad', 'app', 'list', '--display-name', title):
                raise RuntimeError('Existing registration without matching state: ' + title)
            app = graph('POST', 'applications', {'displayName': title, 'signInAudience': 'AzureADMyOrg'})
            state[name] = {'objectId': app['id'], 'clientId': app['appId']}
            args.state.write_text(json.dumps(state, indent=2))
        app = state[name]
        if name == 'api':
            graph('PATCH', 'applications/' + app['objectId'], {'api': {
                'requestedAccessTokenVersion': 2, 'oauth2PermissionScopes': [scope, admin_scope]}})
            graph('PATCH', 'applications/' + app['objectId'], {'identifierUris': [args.url]})
        else:
            graph('PATCH', 'applications/' + app['objectId'], {
                'spa' if name == 'admin' else 'publicClient': {'redirectUris': [clients[name]]},
                'requiredResourceAccess': [{'resourceAppId': state['api']['clientId'],
                                            'resourceAccess': [{'type': 'Scope', 'id': permission(name)}]}]})
        if not az('ad', 'sp', 'list', '--filter', "appId eq '" + app['clientId'] + "'"):
            az('ad', 'sp', 'create', '--id', app['clientId'])
        logging.info('%s %s', title, app['clientId'])
    graph('PATCH', 'applications/' + state['api']['objectId'], {'api': {
        'preAuthorizedApplications': [{'appId': state[n]['clientId'], 'delegatedPermissionIds': [permission(n)]}
                                      for n in clients]}})


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    main()

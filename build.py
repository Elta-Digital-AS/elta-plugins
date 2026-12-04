"""Build Elta MCP plugin packages; never install, authenticate, or publish."""
import argparse
import json
from pathlib import Path
import re
import zipfile
from plugin_common import (ROOT, SECRET, catalog_digest, json_bytes, load_catalog,
                           load_matrix, read_source, target_url, write_archive)

APP_ID = re.compile(r'(?:plugin_)?asdk_app_[0-9a-f]{32}')
CLIENT_ID = re.compile(r'elta_app_[A-Za-z0-9]{17}')


def build(output, mcp_url, openai_app_id, claude_client_id=None, source=ROOT, tool_definitions=None):
    url = target_url(mcp_url)
    if not isinstance(openai_app_id, str) or not APP_ID.fullmatch(openai_app_id):
        raise ValueError('OPENAI_APP_ID_INVALID')
    if tool_definitions is None and (not isinstance(claude_client_id, str) or not CLIENT_ID.fullmatch(claude_client_id)):
        raise ValueError('CLAUDE_CLIENT_ID_INVALID')
    policy = json.loads(read_source(source, 'policy.json'))
    if (set(policy) != {'name', 'version', 'description', 'author', 'catalog', 'catalogSha256', 'skills'}
            or not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', policy['name'])
            or not re.fullmatch(r'\d+\.\d+\.\d+', policy['version'])
            or not isinstance(policy['description'], str) or not policy['description']
            or not isinstance(policy['author'], dict) or not policy['author'].get('name')
            or not isinstance(policy['skills'], list) or not policy['skills']
            or len(policy['skills']) != len(set(policy['skills']))):
        raise ValueError('PLUGIN_POLICY_INVALID')
    catalog = load_catalog(source, policy)
    openai_connection = {'resource': url, 'appId': openai_app_id.removeprefix('plugin_')}
    matrix = load_matrix(source, catalog, policy, url, {
        'ChatGPT web/Work': openai_connection, 'Codex CLI': openai_connection,
        'Claude Code': {'resource': url, 'clientId': claude_client_id},
    })
    shared = {}
    for relative in ['skills/_shared/read-contract.md', 'skills/_shared/mcp-contract.md']:
        shared[relative] = read_source(source, relative)
    for file in (source / 'skills/_shared').rglob('*.md'):
        relative = str(file.relative_to(source))
        shared[relative] = read_source(source, relative)
    for skill in policy['skills']:
        if not isinstance(skill, str) or not re.fullmatch(r'[a-z]+(?:-[a-z]+)*', skill):
            raise ValueError('PLUGIN_SKILL_INVALID')
        relative = f'skills/{skill}/SKILL.md'
        shared[relative] = read_source(source, relative)
    required_skills = {'use-elta-tools', 'find-property', 'summarize-observations', 'remediation-overview', 'customer-summary'}
    if set(policy['skills']) != required_skills:
        raise ValueError('PLUGIN_SKILLS_REQUIRED')
    identity = {key: policy[key] for key in ['name', 'version', 'description', 'author']}
    interface = {'displayName': 'Elta', 'shortDescription': 'Read records, view files and make authorized changes.',
                 'developerName': 'Elta Digital AS', 'capabilities': ['Read', 'Write']}
    extension = {'interface': interface}
    extension['apps'] = './.app.json'
    openai = {'.app.json': json_bytes({'apps': {'elta': {'id': openai_app_id.removeprefix('plugin_'), 'required': True}}})}
    openai['plugin.json'] = json_bytes({
        '$schema': 'https://agent-plugins.org/schemas/1.0.0/plugin.schema.json',
        **identity, 'extensions': {'com.openai': extension},
    })
    claude = {
        '.claude-plugin/plugin.json': json_bytes({**identity, 'mcpServers': './.mcp.json'}),
        '.mcp.json': json_bytes({'mcpServers': {'elta': {'type': 'http', 'url': url,
            'oauth': {'clientId': claude_client_id, 'scopes': ' '.join(catalog['scopes'])},
        }}}),
    }
    connection = json_bytes({
        'resource': url, 'scopes': catalog['scopes'], 'tools': [tool['name'] for tool in catalog['tools']],
        'catalog': './mcp-catalog.json', 'catalogSha256': policy['catalogSha256'],
        'authority': 'Requested scopes are not grants. Elta enforces the selected workspace, live permissions and consent.',
        'writes': 'Explicit user intent and write consent, owner and environment gates, host approval, idempotency and version rules apply.',
        'files': 'Independent file consent and current record authorization apply; links expire after 60 seconds.',
        'openaiRegistration': 'The publisher must configure the registered MCP app to request these scopes and validate native discovery. The app mapping alone grants no additional access.',
        'nativeEvidence': './client-matrix.json',
    })
    common = {**shared, 'connection.json': connection,
              'mcp-catalog.json': read_source(source, 'mcp-catalog.json'),
              'client-matrix.json': read_source(source, 'client-matrix.json'),
              'README.md': read_source(source, 'INSTALL.md'),
              'RELEASE-HISTORY.md': read_source(source, 'RELEASE-HISTORY.md'), 'LICENSE': read_source(source, 'LICENSE')}
    if tool_definitions is not None:
        return build_launch(output, common, identity, catalog, matrix, url, openai, tool_definitions)
    # Validate every byte before creating outputs, including data derived from policy.
    for files in [common, openai, claude]:
        if any(SECRET.search(data.decode('utf-8')) for data in files.values()):
            raise ValueError('PLUGIN_ARTIFACT_SECRET')
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    artifacts = []
    for platform, specific in [('openai', openai), ('claude', claude)]:
        files = {**common, **specific}
        folder = output / platform
        for relative, data in sorted(files.items()):
            file = folder / relative
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(data)
        archive = output / f"{policy['name']}-{platform}-{policy['version']}.zip"
        digest = write_archive(archive, files, compresslevel=9)
        artifacts.append({'platform': platform, 'path': str(archive), 'sha256': digest})
    (output / 'artifacts.json').write_bytes(json_bytes({'version': policy['version'], 'artifacts': artifacts}))
    return artifacts


def launch_definitions(definitions, catalog):
    expected = {tool['name']: tool for tool in catalog['tools']}
    if not isinstance(definitions, list) or expected.keys() & {'execute', 'execute_program', 'search_operations'}:
        raise ValueError('LAUNCH_TOOL_DEFINITIONS_INVALID')
    checked = {}
    fields = {'name', 'operationId', 'title', 'description', 'inputSchema',
              'outputSchema', 'annotations', 'sync'}
    for tool in definitions:
        if not isinstance(tool, dict) or set(tool) - {'_meta'} != fields or not isinstance(tool['name'], str):
            raise ValueError('LAUNCH_TOOL_DEFINITIONS_INVALID')
        name = tool['name']
        record = expected.get(name)
        if (not record or name in checked
                or tool['operationId'] != record['operationId']
                or any(not isinstance(tool[key], str) or not tool[key].strip() for key in ['title', 'description'])
                or any(not isinstance(tool[key], dict) or tool[key].get('type') != 'object'
                       for key in ['inputSchema', 'outputSchema'])
                or tool['annotations'] != {
                    'readOnlyHint': not record['write'], 'destructiveHint': record['destructive'],
                    'idempotentHint': True, 'openWorldHint': False}
                or any(type(flag) is not bool for flag in tool['annotations'].values())
                or type(tool['sync']) is not bool
                or tool.get('_meta') != ({'openai/fileParams': ['file', 'files']}
                                         if name == 'start_observation_photo_upload' else None)):
            raise ValueError('LAUNCH_TOOL_DEFINITIONS_INVALID')
        checked[name] = tool
    if checked.keys() != expected.keys():
        raise ValueError('LAUNCH_TOOL_DEFINITIONS_INVALID')
    return [checked[name] for name in sorted(checked)]


def description_audit(tools):
    by_description = {}
    for tool in tools:
        by_description.setdefault(tool['description'], []).append(tool['name'])
    duplicates = sorted(sorted(names) for names in by_description.values() if len(names) > 1)
    return {
        'toolCount': len(tools),
        'distinctDescriptionCount': len(by_description),
        'duplicateDescriptions': duplicates,
        'submissionReady': not duplicates,
    }


def build_launch(output, common, identity, catalog, matrix, url, openai, export):
    if not isinstance(export, dict) or set(export) != {'catalog', 'tools'} or export['catalog'] != catalog:
        raise ValueError('LAUNCH_CATALOG_DRIFT')
    tools = launch_definitions(export['tools'], catalog)
    launch = matrix['launchPackaging']
    scopes = catalog['scopes']
    native = {**identity, 'version': launch['nativeVersion'], 'mcpServers': './.mcp.json'}
    if (not re.fullmatch(r'\d+\.\d+\.\d+', native['version'])
            or launch['privateInstallAcceptance'] != 'unverified'
            or launch['directoryApproval'] != 'unverified'
            or launch['directoryPolicy']['section'] != '6.2(b)'):
        raise ValueError('LAUNCH_PROFILE_INVALID')
    packages = {
        'native-claude-code': {
            '.claude-plugin/plugin.json': json_bytes(native),
            '.mcp.json': json_bytes({'mcpServers': {'elta': {
                'type': 'http', 'url': url, 'oauth': {'scopes': ' '.join(scopes)}}}}),
        },
        'native-codex': {
            '.codex-plugin/plugin.json': json_bytes({**native, 'interface': {
                'displayName': 'Elta', 'shortDescription': native['description'],
                'developerName': identity['author']['name'], 'capabilities': ['Read', 'Write'],
            }}),
            '.mcp.json': json_bytes({'mcpServers': {'elta': {'url': url, 'scopes': scopes}}}),
        },
        'private-chatgpt': openai,
        'private-codex-workspace': openai,
        'private-claude': {
            'registration.json': json_bytes({
                'transport': 'streamable-http', 'resource': url, 'requestedScopes': scopes,
                'registration': 'publisher-registered-hosted-oauth',
                'callback': 'Use the callback supplied by the Claude workspace.',
            }),
        },
        'openai-plugin-directory': {
            'directory-tools.json': json_bytes({
                'policy': launch['directoryPolicy'],
                **description_audit(tools),
                'tools': [{key: value for key, value in tool.items() if key not in {'sync', 'operationId'}}
                          for tool in tools],
            }),
        },
    }
    if set(launch['profiles']) != set(packages):
        raise ValueError('LAUNCH_PROFILE_INVALID')
    catalog_tools = catalog['tools']
    writes = [tool['name'] for tool in catalog_tools if tool['write']]
    files = [tool['name'] for tool in catalog_tools if tool['file'] and not tool['write']]
    upload = next(tool for tool in tools if tool['name'] == 'start_observation_photo_upload')
    output = Path(output)
    bundles = []
    for name, specific in packages.items():
        profile = launch['profiles'][name]
        code = name in {'native-claude-code', 'native-codex'}
        if (profile['mode'] != ('code-mode' if code else 'named-tools')
                or profile['externalAcceptance'] != 'unverified'
                or profile['attachmentTransport'] not in {'native-declarations', 'openai-fileParams'}):
            raise ValueError('LAUNCH_PROFILE_INVALID')
        directory = name == 'openai-plugin-directory'
        version = native['version'] if code else identity['version']
        manifest = {
            **profile, 'resource': url, 'requestedScopes': scopes,
            'catalogSha256': matrix['catalogSha256'],
            'discovery': 'search_operations' if code else 'tools/list',
            'executor': 'execute_program' if code else None,
            'executorScope': 'metadata-reads-only' if code else None,
            'confirmation': 'individual-named-write-tool',
            'fileDelivery': 'individual-named-file-tool',
            'hostRestrictions': {
                'format': 'exact-catalog-tool-names-v1',
                'application': ['discovery', 'dispatch'],
                'unenforceable': 'withhold',
            },
            'individualTools': {
                'nativeConfirmation': writes,
                'fileDelivery': files,
                'uploads': {
                    'namedTools': ['start_observation_photo_upload', 'complete_observation_photo_upload',
                                   'get_observation_photo_upload'],
                    'transport': profile['attachmentTransport'],
                    **({'_meta': upload['_meta']}
                       if profile['attachmentTransport'] == 'openai-fileParams' else {}),
                },
            },
            'syncTools': [tool['name'] for tool in tools if tool['sync']],
            'namedToolManifest': './directory-tools.json' if directory else None,
        }
        files_to_write = {**common, **specific, 'connection.json': json_bytes(manifest)}
        if any(SECRET.search(data.decode('utf-8')) for data in files_to_write.values()):
            raise ValueError('PLUGIN_ARTIFACT_SECRET')
        bundles.append((name, version, manifest, files_to_write))
    output.mkdir(parents=True, exist_ok=False)
    marketplace = output / '.agents/plugins/marketplace.json'
    marketplace.parent.mkdir(parents=True)
    marketplace.write_bytes(json_bytes({
        'name': identity['name'], 'interface': {'displayName': 'Elta'},
        'plugins': [{'name': identity['name'],
                     'source': {'source': 'local', 'path': './native-codex'},
                     'policy': {'installation': 'AVAILABLE', 'authentication': 'ON_USE'},
                     'category': 'Productivity'}],
    }))
    artifacts = []
    for name, version, manifest, files_to_write in bundles:
        for relative, data in sorted(files_to_write.items()):
            file = output / name / relative
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(data)
        filename = f"{identity['name']}-{name}-{version}.zip"
        # Stored entries are identical across zlib versions as well as builds.
        digest = write_archive(output / filename, files_to_write, compression=zipfile.ZIP_STORED)
        artifacts.append({
            'candidate': name, 'archive': filename, 'sha256': digest,
            'manifest': f'{name}/connection.json', 'resource': url,
            'requestedScopes': scopes, 'registration': manifest['registration'],
            'mode': manifest['mode'],
        })
    (output / 'artifacts.json').write_bytes(json_bytes({'artifacts': artifacts}))
    return artifacts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True)
    parser.add_argument('--tool-definitions', type=Path,
                        help='Canonical MCP export. When supplied, build all launch candidates.')
    parser.add_argument('--mcp-url', required=True)
    parser.add_argument('--openai-app-id', required=True, help='Registered MCP app mapping; publisher host scope request must match the catalog')
    parser.add_argument('--claude-client-id', help='Public OAuth client ID for the legacy registered build')
    args = parser.parse_args()
    try:
        definitions = json.loads(args.tool_definitions.read_bytes()) if args.tool_definitions else None
        print(json.dumps({'artifacts': build(args.output, args.mcp_url, args.openai_app_id,
                                              args.claude_client_id, tool_definitions=definitions)}))
    except (ValueError, OSError, KeyError, TypeError):
        parser.exit(1, 'PLUGIN_BUILD_REFUSED: check catalog/policy, target, public connection IDs, source files and unused output path.\n')


if __name__ == '__main__':
    main()

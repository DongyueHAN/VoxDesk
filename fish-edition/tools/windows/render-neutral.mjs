#!/usr/bin/env node
// SPDX-License-Identifier: GPL-3.0-only
// Builds the public preview only. Does not install or read host profiles.
import fs from 'node:fs';
import { pathToFileURL } from 'node:url';
import { join, resolve } from 'node:path';
import { Script } from 'node:vm';
import { createHash } from 'node:crypto';

const args = process.argv.slice(2);
if (args.length !== 2) throw Error('Usage: node render-neutral.mjs <platforms/windows/arch> <new output client.js>');
const root = resolve(args[0]);
const input = (relative) => fs.readFileSync(join(root, relative), 'utf8');
const { wire } = await import(pathToFileURL(join(root, 'plugin/voice/wire-contract.mjs')).href);
const pieces = [
  '00-desktop-view.jsfrag', '10-media-session.jsfrag', '20-widget-and-work-state.jsfrag',
  '30-work-policy.generated', '40-workbench-and-chat-ui.jsfrag',
  '50-dsh-request-transport.jsfrag', '60-chat-delivery-and-view.jsfrag',
  '70-dsh-shell-adapter.jsfrag',
];
const replaceOnce = (source, token, replacement) => {
  if (source.split(token).length !== 2) throw Error('Expected exactly one renderer token ' + token);
  return source.replace(token, () => replacement);
};
const placeholder = (shape) => {
  if(process.env.LOCAL_FISH_PORTRAIT)return 'data:image/png;base64,'+fs.readFileSync(process.env.LOCAL_FISH_PORTRAIT).toString('base64');
  const svg = '<svg xmlns="http://www.w3.org/2000/svg" width="96" height="96" viewBox="0 0 96 96">'
    + '<rect width="96" height="96" rx="22" fill="#e9e2f8"/>'
    + shape + '</svg>';
  return 'data:image/svg+xml;base64,' + Buffer.from(svg, 'utf8').toString('base64');
};
let source = pieces.map((name) => name.endsWith('.generated')
  ? input('plugin/voice/work-intent.mjs').replace(/^export (?=function )/gmu, '').trimEnd() + '\n'
  : input('renderer-src/' + name)).join('');
source = replaceOnce(source, '/*PURPLE_WIRE_CONTRACT*/', 'const purpleWire=Object.freeze(' + JSON.stringify(wire) + ');');
source = replaceOnce(source, '__XIAOZI_PORTRAIT__', JSON.stringify(placeholder('<circle cx="48" cy="48" r="21" fill="#745db2"/>')));
source = replaceOnce(source, '__XIAOZI_MARK__', JSON.stringify(placeholder('<path d="M48 18 78 48 48 78 18 48Z" fill="#745db2"/>')));
source = replaceOnce(source, '__XIAOZI_CUES__', '[]');
if (source.includes('__XIAOZI_')) throw Error('Unfilled renderer token');
new Script(source, { filename: 'public-preview-client.js' }); // parse only, never execute the renderer
fs.writeFileSync(resolve(args[1]), source, { flag: 'wx' });
console.log('Public preview (neutral images; no wake cue), SHA-256:', createHash('sha256').update(source).digest('hex'));

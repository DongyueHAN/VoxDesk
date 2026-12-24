#!/usr/bin/env node
// SPDX-License-Identifier: GPL-3.0-only
// Functional controls written for the public tree; no audio, host or user inputs.
import assert from 'node:assert/strict';
import { numericSpeechSpan } from '../../platforms/windows/arch/plugin/voice/numeric-speech.mjs';
import { englishContextSpeechSpan } from '../../platforms/windows/arch/plugin/voice/english-context.mjs';
import { filenameSpeechSpan } from '../../platforms/windows/arch/plugin/voice/filename-speech.mjs';
import { wire,writePcmHeader } from '../../platforms/windows/arch/plugin/voice/wire-contract.mjs';

assert.match(numericSpeechSpan('7*8','7*8',true,'arithmetic'),/^7乘(?:以)?8$/u);
assert.equal(numericSpeechSpan('7*8','7*8',false,'arithmetic'),'7*8');
assert.equal(numericSpeechSpan('7*8.txt','7*8.txt',true,'arithmetic'),'7*8.txt');
assert.match(filenameSpeechSpan('a+b.txt','a+b.txt',true,true),/加号/u);
assert.equal(filenameSpeechSpan('a+b.txt','a+b.txt',true,false),'a+b.txt');
assert.equal(filenameSpeechSpan('a+b.txt','a+b.txt',false,true),'a+b.txt');
assert.equal(englishContextSpeechSpan('打开Wi–Fi','打开Wi–Fi',true,'network'),'打开Wi-Fi');
assert.equal(englishContextSpeechSpan('打开Wi–Fi','打开Wi–Fi',true,false),'打开Wi–Fi');
assert.equal(englishContextSpeechSpan('打开Wi–Fi','打开Wi–Fi',false,'network'),'打开Wi–Fi');
const header=Buffer.alloc(wire.headerBytes);
writePcmHeader(header,7,9);
assert.equal(header.readUInt32BE(0),7);
assert.equal(header.readUInt32BE(4),9);
assert.equal(wire.rateHz,24000);
console.log('PASS public rule fixtures and PCM header contract (no host or audio)');

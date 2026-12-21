#!/usr/bin/env python3
"""Fake lane agent for offline tests. Usage: fake_agent.py <lane> <behaviour> <prompt>

behaviour:
  ok      writes hello.txt in cwd, prints a report, exits 0
  quota   prints a quota limit error to stderr, exits 1
  quota0  prints a quota limit error to stdout, exits 0
  fail    non-quota failure, exits 3
Records the received prompt to $FAKE_PROMPTS_DIR/<lane>.txt.
"""
import os
import sys

lane, behaviour, prompt = sys.argv[1], sys.argv[2], sys.argv[3]
pd = os.environ.get('FAKE_PROMPTS_DIR')
if pd:
    with open(os.path.join(pd, lane + '.txt'), 'w') as f:
        f.write(prompt)
if behaviour == 'ok':
    with open('hello.txt', 'w') as f:
        f.write(f'hello from {lane}\n')
    print(f'# {lane} report\nwrote hello.txt')
    sys.exit(0)
if behaviour == 'premium':
    print('You have exhausted your premium requests.', file=sys.stderr)
    sys.exit(1)
if behaviour == 'quota':
    print('working...')
    print("ERROR: You've hit your usage limit. Try again later.", file=sys.stderr)
    sys.exit(1)
if behaviour == 'quota0':
    print('Error: RESOURCE_EXHAUSTED (code 429): You have exhausted your capacity on this model.')
    sys.exit(0)
print('something else broke: segfault in test runner')
sys.exit(3)

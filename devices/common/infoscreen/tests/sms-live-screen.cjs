'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const source = fs.readFileSync(
    path.join(__dirname, '..', 'base', 'app.js'), 'utf8');
const start = source.indexOf('async function smsCheck(st)');
const end = source.indexOf("\non('sms-list'", start);
assert(start >= 0 && end > start, 'smsCheck not found');
const smsCheck = source.slice(start, end);

async function runCase({ page = 3, screen = false, unread, open = null,
    initialUnread = [], messages = [{ id: 55, state: 'received' }],
    locked = false }) {
    const events = [];
    const context = {
        P: { sms: 3 },
        page,
        blank: false,
        locked: false,
        window: { T551M: { isLocked: () => context.__uiLocked } },
        smsHiddenRevision: undefined,
        smsUnread: initialUnread,
        smsOpen: open,
        smsList: messages.slice(),
        __uiLocked: locked,
        T551M: { isLocked: () => false },
        loadSms: async () => {
            events.push('load');
            context.smsList = messages.slice();
            return context.smsList;
        },
        openSms: id => events.push(`open:${id}`),
        markSmsRead: () => events.push('read'),
        showPage: value => events.push(`page:${value}`),
        setBlank: value => events.push(`blank:${value}`),
        toast: value => events.push(`toast:${value}`),
    };
    vm.createContext(context);
    vm.runInContext(smsCheck, context);
    context.poll = unread => context.smsCheck({ sms: { screen, unread } });
    await context.poll(unread);
    return events;
}

(async () => {
    const baseline = await runCase({ page: 3, screen: false, unread: [] });
    assert.deepStrictEqual(baseline, []);

    const liveSms = await runCase({
        page: 3,
        screen: false,
        unread: [55],
    });
    assert.deepStrictEqual(liveSms, ['load', 'open:55', 'read']);

    const offPage = await runCase({
        page: 0,
        screen: false,
        unread: [55],
    });
    assert.deepStrictEqual(offPage, []);

    // New SMS arrives while the lock screen is up. The poll while locked must
    // not touch the hidden list; the first poll after unlock must reload it.
    const events = [];
    const messages = [
        { id: 55, state: 'received' },
        { id: 56, state: 'received' },
    ];
    const context = {
        P: { sms: 3 },
        page: 3,
        blank: false,
        locked: false,
        window: { T551M: { isLocked: () => context.__uiLocked } },
        smsHiddenRevision: undefined,
        smsUnread: [],
        smsOpen: null,
        smsList: [messages[0]],
        __uiLocked: true,
        T551M: { isLocked: () => false },
        loadSms: async () => {
            events.push('load');
            context.smsList = messages.slice();
            return context.smsList;
        },
        openSms: id => events.push(`open:${id}`),
        markSmsRead: () => events.push('read'),
        showPage: value => events.push(`page:${value}`),
        setBlank: value => events.push(`blank:${value}`),
        toast: value => events.push(`toast:${value}`),
    };
    vm.createContext(context);
    vm.runInContext(smsCheck, context);
    await context.smsCheck({ sms: { screen: false, unread: [56] } });
    assert.deepStrictEqual(events, [], 'locked poll leaves the list alone');
    context.__uiLocked = false;
    await context.smsCheck({ sms: { screen: false, unread: [56] } });
    assert.deepStrictEqual(events, ['load', 'open:56', 'read']);

    console.log('PASS: screen SMS page refreshes new unread, including after unlock');
})().catch(error => {
    console.error(error);
    process.exitCode = 1;
});

(function () {
    if (window.OFtoggleKeyboard) {
        return;
    }

    var ENABLED_KEY = 'openflight.keyboard';
    var enabled = localStorage.getItem(ENABLED_KEY) !== 'off';
    var target = null;
    var shifted = false;
    var root = null;

    var LAYOUT = [
        ['1', '2', '3', '4', '5', '6', '7', '8', '9', '0', '-', '_'],
        ['q', 'w', 'e', 'r', 't', 'y', 'u', 'i', 'o', 'p', '@', '.'],
        ['a', 's', 'd', 'f', 'g', 'h', 'j', 'k', 'l', '/', ':'],
        ['SHIFT', 'z', 'x', 'c', 'v', 'b', 'n', 'm', ',', '?', 'DEL'],
        ['SPACE', 'ENTER', 'HIDE'],
    ];

    var WIDE = ['SHIFT', 'SPACE', 'ENTER', 'DEL', 'HIDE'];

    // SHIFT turns the number and punctuation keys into symbols, for
    // things like Wi-Fi passwords.
    var SHIFTED = {
        '1': '!', '2': '@', '3': '#', '4': '$', '5': '%', '6': '^',
        '7': '&', '8': '*', '9': '(', '0': ')', '-': '=', '_': '+',
        '@': '~', '.': '"', '/': '\\', ':': ';', ',': "'", '?': '|',
    };

    function isEditable(el) {
        if (!el || !el.tagName) {
            return false;
        }

        var tag = el.tagName.toLowerCase();

        if (tag !== 'input' && tag !== 'textarea') {
            return false;
        }

        if (el.readOnly || el.disabled) {
            return false;
        }

        if (tag === 'input') {
            var type = (el.type || 'text').toLowerCase();

            if (['checkbox', 'radio', 'file', 'range', 'color', 'date',
                 'datetime-local', 'month', 'time', 'week'].indexOf(type)
                >= 0) {
                return false;
            }
        }

        return true;
    }

    function injectStyle() {
        if (document.getElementById('of-kb-style')) {
            return;
        }

        var style = document.createElement('style');
        style.id = 'of-kb-style';
        style.textContent = [
            '.of-keys { position: fixed; left: 0; right: 0; bottom: 0;',
            '  z-index: 9999; display: none;',
            '  background: var(--of-surface, #16181a);',
            '  border-top: 1px solid var(--of-border-soft, #333);',
            '  padding: 6px 8px calc(10px + env(safe-area-inset-bottom));',
            '  touch-action: manipulation; }',
            '.of-keys.of-show { display: block; }',
            '.of-krow { display: flex; gap: 4px; margin: 4px 0;',
            '  justify-content: center; }',
            '.of-key { flex: 1 1 0; min-width: 28px; height: 44px;',
            '  border-radius: 4px;',
            '  border: 1px solid var(--of-border-soft, #333);',
            '  background: var(--of-bg, #0e0f10);',
            '  color: var(--of-text, #fff);',
            '  font-size: 16px; font-weight: 600; cursor: pointer;',
            '  user-select: none; -webkit-user-select: none; }',
            '.of-key.of-wide { flex: 3 1 0; font-size: 13px; }',
            '.of-key.of-shift { border-color: var(--of-accent, #d4af37); }',
            '.of-key:active { background: var(--of-accent, #d4af37);',
            '  color: var(--of-accent-fg, #0b0b0c); }',
            '.of-keys { user-select: none; -webkit-user-select: none; }',
            'body.of-kb-open .nicegui-content {',
            '  padding-bottom: 300px !important; }',
        ].join('\n');

        document.head.appendChild(style);
    }

    function build() {
        injectStyle();

        root = document.createElement('div');
        root.className = 'of-keys';
        root.setAttribute('role', 'group');
        root.setAttribute('aria-label', 'On-screen keyboard');

        // Keep the focused field focused when tapping a key.
        root.addEventListener('mousedown', function (event) {
            event.preventDefault();
        }, true);
        root.addEventListener('pointerdown', function (event) {
            event.preventDefault();
        }, true);

        LAYOUT.forEach(function (row) {
            var rowEl = document.createElement('div');
            rowEl.className = 'of-krow';

            row.forEach(function (key) {
                var btn = document.createElement('button');
                btn.type = 'button';
                btn.className = 'of-key';

                if (WIDE.indexOf(key) >= 0) {
                    btn.classList.add('of-wide');
                }

                if (key === 'SHIFT') {
                    btn.classList.add('of-shift');
                }

                btn.textContent = label(key);

                btn.addEventListener('click', function () {
                    press(key, btn);
                });

                rowEl.appendChild(btn);
            });

            root.appendChild(rowEl);
        });

        document.body.appendChild(root);
    }

    function label(key) {
        switch (key) {
            case 'DEL': return '⌫';
            case 'ENTER': return 'ENTER';
            case 'SPACE': return 'SPACE';
            case 'HIDE': return 'HIDE';
            case 'SHIFT': return shifted ? 'SHIFT ▲' : 'SHIFT';
            default:
                if (shifted && SHIFTED[key]) {
                    return SHIFTED[key];
                }
                return shifted && /^[a-z]$/.test(key)
                    ? key.toUpperCase() : key;
        }
    }

    function relabel() {
        if (!root) {
            return;
        }

        var buttons = root.querySelectorAll('.of-key');
        var index = 0;

        LAYOUT.forEach(function (row) {
            row.forEach(function (key) {
                var btn = buttons[index++];

                if (btn) {
                    btn.textContent = label(key);
                }
            });
        });
    }

    function bringToTop(el) {
        // Park the field just below the fixed header: on the small
        // kiosk display, centering hides it behind the keyboard.
        try {
            var header = document.querySelector('.q-header');
            var headerBottom = header
                ? header.getBoundingClientRect().bottom : 0;

            var node = el.parentElement;
            var scroller = document.scrollingElement;

            while (node && node !== document.documentElement) {
                var style = getComputedStyle(node);

                if (/(auto|scroll|overlay)/.test(style.overflowY)
                        && node.scrollHeight > node.clientHeight + 4) {
                    scroller = node;
                    break;
                }

                node = node.parentElement;
            }

            var delta = el.getBoundingClientRect().top
                - (headerBottom + 16);

            if (Math.abs(delta) > 4) {
                if (scroller === document.scrollingElement) {
                    window.scrollBy(0, delta);
                } else {
                    scroller.scrollTop += delta;
                }
            }

        } catch (e) {}
    }

    function show() {
        if (!root) {
            build();
        }

        // Rebuild keeps the theme classes fresh and code simple;
        // only rebuild when hidden to avoid churn while typing.
        root.classList.add('of-show');
        document.body.classList.add('of-kb-open');

        if (target) {
            setTimeout(function () {
                bringToTop(target);
            }, 300);
        }
    }

    function hide() {
        if (root) {
            root.classList.remove('of-show');
        }

        document.body.classList.remove('of-kb-open');
    }

    // Number (and email) inputs have no caret API: selectionStart is
    // null and setRangeText throws, which used to swallow every key.
    // Those fields are edited at the end of their value instead.
    function hasCaret(el) {
        try {
            return el.selectionStart !== null
                && el.selectionStart !== undefined
                && typeof el.setRangeText === 'function';
        } catch (e) {
            return false;
        }
    }

    function insert(text) {
        if (!target) {
            return;
        }

        target.focus();

        if (shifted && /^[a-z]$/.test(text)) {
            text = text.toUpperCase();
        }

        if (!hasCaret(target)) {
            target.value = target.value + text;
            target.dispatchEvent(new Event('input', { bubbles: true }));
            return;
        }

        var start = target.selectionStart;
        var end = target.selectionEnd;

        if (start === null || start === undefined) {
            start = target.value.length;
            end = start;
        }

        if (typeof target.setRangeText === 'function') {
            target.setRangeText(text, start, end, 'end');
        } else {
            target.value += text;
        }

        target.dispatchEvent(new Event('input', { bubbles: true }));
    }

    function press(key, btn) {
        if (!target) {
            return;
        }

        var start;
        var end;

        switch (key) {
            case 'SHIFT':
                shifted = !shifted;
                relabel();
                return;

            case 'HIDE':
                if (target) {
                    target.blur();
                }

                hide();
                return;

            case 'DEL':
                target.focus();

                if (!hasCaret(target)) {
                    target.value = String(target.value).slice(0, -1);
                    target.dispatchEvent(
                        new Event('input', { bubbles: true })
                    );
                    return;
                }

                start = target.selectionStart;
                end = target.selectionEnd;

                if (start === null || start === undefined) {
                    return;
                }

                if (start === end && start > 0) {
                    target.setRangeText('', start - 1, start, 'end');
                } else {
                    target.setRangeText('', start, end, 'end');
                }

                target.dispatchEvent(
                    new Event('input', { bubbles: true })
                );
                return;

            case 'ENTER':
                target.blur();
                hide();
                return;

            case 'SPACE':
                insert(' ');
                return;

            default:
                insert(shifted && SHIFTED[key] ? SHIFTED[key] : key);
        }

        if (shifted && (/^[a-z]$/.test(key) || SHIFTED[key])) {
            shifted = false;
            relabel();
        }
    }

    document.addEventListener('focusin', function (event) {
        if (!enabled) {
            return;
        }

        if (isEditable(event.target)) {
            target = event.target;
            show();
        }
    });

    // Tapping a field that ALREADY has focus fires no focusin (the
    // HIDE key leaves it focused), so a plain click also opens the
    // keyboard. The scroll shim suppresses clicks that end drags,
    // so scrolling never pops the keyboard by accident.
    document.addEventListener('click', function (event) {
        if (!enabled) {
            return;
        }

        if (isEditable(event.target)) {
            target = event.target;
            show();
        }
    });

    document.addEventListener('focusout', function (event) {
        if (!isEditable(event.target)) {
            return;
        }

        // Focus may be moving to ANOTHER editable field (tap a
        // different input): keep the keyboard up and follow it.
        // Only hide when nothing editable holds focus.
        setTimeout(function () {
            var active = document.activeElement;

            if (isEditable(active)) {
                target = active;
                show();
                return;
            }

            hide();
        }, 250);
    });

    window.OFtoggleKeyboard = function () {
        enabled = !enabled;
        localStorage.setItem(ENABLED_KEY, enabled ? 'on' : 'off');

        if (enabled) {
            if (!target || !isEditable(target)) {
                target = document.querySelector(
                    'input.q-field__native, input:not([type]), '
                    + 'input[type=text], textarea'
                );
            }

            if (target && isEditable(target)) {
                show();
            }
        } else {
            hide();
        }
    };

    if (enabled && 'ontouchstart' in window) {
        // Touch kiosks: nothing to do until a field is focused.
    }
})();

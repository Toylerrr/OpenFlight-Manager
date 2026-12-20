(function () {
    // Input note: the rig's FT5x06 touch overlay enumerates as a
    // MOUSE (kernel binds it to mouse0), so touches arrive as
    // mouse-type pointer events. The shim therefore drives on
    // ANY pointer type; interactive elements are excluded from
    // drag starts and drags suppress their trailing click.

    const INTERACTIVE = 'button, a, input, textarea, select, ' +
        'label, .q-toggle, .q-checkbox, [role="button"]';

    function scroller(node) {
        while (node && node !== document.documentElement) {
            if (node.nodeType === 1) {
                const style = getComputedStyle(node);

                if (/(auto|scroll|overlay)/.test(style.overflowY)
                        && node.scrollHeight > node.clientHeight + 4) {
                    return node === document.body
                        ? document.scrollingElement
                        : node;
                }
            }

            node = node.parentElement;
        }

        return document.scrollingElement;
    }

    function bounds(el) {
        return Math.max(0, el.scrollHeight - el.clientHeight);
    }

    // Visual rubber-band: the scroll position itself cannot leave
    // its range, so the overscroll is shown as a transform on the
    // scroller's first child and springs back on release.
    function rubber(el, offset) {
        const child = el.firstElementChild || el;

        if (offset > 1) {
            child.dataset.ofhRubber = '1';
            child.style.transform =
                'translateY(' + Math.round(offset * 0.4) + 'px)';
        } else if (child.dataset.ofhRubber) {
            delete child.dataset.ofhRubber;
            child.style.transform = '';
        }
    }

    let drag = null;
    let raf = null;
    let suppressClickUntil = 0;

    function stopRaf() {
        if (raf) {
            cancelAnimationFrame(raf);
            raf = null;
        }
    }

    // Diagnostics: one report per page about the display's
    // pointer setup, fetched to /of-diag straight from JS so it
    // reaches manager.log even when scroll never works.
    let reported = false;

    function report(firstPointerType) {
        if (reported) {
            return;
        }

        reported = true;

        fetch('/of-diag?coarse='
            + window.matchMedia('(pointer: coarse)').matches
            + '&type=' + encodeURIComponent(firstPointerType || 'none')
            + '&native=' + ('ontouchstart' in window)
            + '&ua=' + encodeURIComponent(
                navigator.userAgent.slice(0, 80)))
            .catch(function () {});
    }

    report('');
    window.setTimeout(function () {
        report('timeout-no-pointer');
    }, 4000);

    document.addEventListener('pointerdown', function (event) {
        report(event.pointerType);

        if (drag) {
            return;
        }

        if (event.target.closest(INTERACTIVE)) {
            return;
        }

        stopRaf();

        const el = scroller(event.target);

        drag = {
            id: event.pointerId,
            el: el,
            startY: event.clientY,
            startScroll: el.scrollTop,
            samples: [[performance.now(), event.clientY]],
            moved: false,
        };

        rubber(el, 0);
    }, true);

    document.addEventListener('pointermove', function (event) {
        if (!drag || event.pointerId !== drag.id) {
            return;
        }

        const delta = drag.startY - event.clientY;
        const now = performance.now();

        drag.samples.push([now, event.clientY]);

        // Phone-style velocity: keep a trailing 90 ms sample
        // window so a quick flick at finger-lift is captured
        // accurately.
        while (drag.samples.length > 2
                && now - drag.samples[0][0] > 90) {
            drag.samples.shift();
        }

        if (Math.abs(delta) > 4) {
            drag.moved = true;
        }

        if (drag.moved) {
            const el = drag.el;
            const max = bounds(el);
            const next = drag.startScroll + delta;
            let visual = 0;

            if (next < 0) {
                visual = next;
                el.scrollTop = 0;
            } else if (next > max) {
                visual = next - max;
                el.scrollTop = max;
            } else {
                el.scrollTop = next;
            }

            rubber(el, visual);
            event.preventDefault();
        }
    }, {passive: false});

    // Fling runs frame-time based, so the glide feels identical
    // whatever refresh rate; it ends when the scroll edge is
    // reached or the velocity decays below perception.
    function inertia(el, pxPerMs) {
        let v = pxPerMs;
        let last = performance.now();

        step();

        function step() {
            raf = requestAnimationFrame(function (now) {
                const dt = Math.min(64, now - last) || 16;
                last = now;

                const stepPx = v * dt;
                const max = bounds(el);
                const next = el.scrollTop + stepPx;

                if ((stepPx < 0 && next <= 0)
                        || (stepPx > 0 && next >= max)) {
                    el.scrollTop = Math.max(0, Math.min(max, next));
                    rubber(el, 0);
                    raf = null;
                    return;
                }

                el.scrollTop = next;

                v *= Math.pow(0.996, dt);

                if (Math.abs(v) < 0.02) {
                    raf = null;
                    return;
                }

                step();
            });
        }
    }

    document.addEventListener('pointerup', function (event) {
        if (!drag || event.pointerId !== drag.id) {
            return;
        }

        const finished = drag;
        drag = null;

        if (!finished.moved) {
            return;
        }

        suppressClickUntil = performance.now() + 250;

        const samples = finished.samples;
        const span = samples[samples.length - 1][0] - samples[0][0];

        if (span > 0) {
            const pxPerMs = (samples[0][1]
                - samples[samples.length - 1][1]) / span;

            if (Math.abs(pxPerMs) > 0.15) {
                inertia(finished.el, pxPerMs);
                return;
            }
        }

        rubber(finished.el, 0);
    });

    document.addEventListener('pointercancel', function (event) {
        if (drag && event.pointerId === drag.id) {
            rubber(drag.el, 0);
            drag = null;
        }
    });

    // A scroll-drag that ends over a control must not click it.
    document.addEventListener('click', function (event) {
        if (performance.now() < suppressClickUntil) {
            event.preventDefault();
            event.stopPropagation();
        }
    }, true);

    // Take over native panning only once the shim is active, so a
    // failed script leaves the browser's default scrolling intact.
    document.body.style.touchAction = 'none';
})();

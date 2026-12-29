/* Keeps the Birdy's live picture moving while it is on screen, one
 * frame after the other, so a slow Wi-Fi only lowers the frame rate.
 * Nothing is asked for while no picture is visible, which lets the
 * Birdy's camera sleep.
 *
 * A picture with data-ball="x,y,r" also has the ball's brightness and
 * the sharpness of its edge measured, as Birdy's own page does. */
(function () {
    if (window.OFbirdyInstalled) {
        return;
    }

    window.OFbirdyInstalled = true;

    var W = 640, H = 400, measuredAt = 0;

    function measure(canvas) {
        var ball = (canvas.dataset.ball || '').split(',').map(Number);

        if (ball.length !== 3 || !ball.every(isFinite)
                || Date.now() - measuredAt < 400) {
            return;
        }

        measuredAt = Date.now();

        var data = canvas.getContext('2d').getImageData(0, 0, W, H).data;
        var x = ball[0], y = ball[1], r = ball[2];

        // Between pixels, so a fine turn of the lens shows.
        function at(px, py) {
            var i = Math.floor(px), j = Math.floor(py);

            if (i < 0 || j < 0 || i >= W - 1 || j >= H - 1) {
                return null;
            }

            var a = px - i, b = py - j, k = (j * W + i) * 4, d = W * 4;

            return (data[k] * (1 - a) + data[k + 4] * a) * (1 - b)
                + (data[k + d] * (1 - a) + data[k + d + 4] * a) * b;
        }

        var count = 0, sum = 0, hot = 0, inner = r * 0.8;

        for (var j = Math.ceil(y - inner); j <= y + inner; j++) {
            for (var i = Math.ceil(x - inner); i <= x + inner; i++) {
                if (i < 0 || j < 0 || i >= W || j >= H
                        || Math.hypot(i - x, j - y) > inner) {
                    continue;
                }

                var value = data[(j * W + i) * 4];
                sum += value;
                count += 1;
                hot += value >= 250 ? 1 : 0;
            }
        }

        // Focus: the steepest step across the ball's rim relative to
        // its contrast, averaged round the rim.
        var edges = 0, steps = 0;

        for (var n = 0; n < 72; n++) {
            var dx = Math.cos(n * Math.PI / 36);
            var dy = Math.sin(n * Math.PI / 36);
            var high = 0, low = 255, steepest = 0, before = null;

            for (var s = r - 6; s <= r + 6; s += 0.5) {
                var here = at(x + dx * s, y + dy * s);

                if (here === null) {
                    break;
                }

                high = Math.max(high, here);
                low = Math.min(low, here);

                if (before !== null) {
                    steepest = Math.max(steepest, before - here);
                }

                before = here;
            }

            if (high - low > 15) {
                steps += steepest * 2 / (high - low);
                edges += 1;
            }
        }

        if (count) {
            window.emitEvent('of_birdy_light', {
                mean: sum / count,
                hot: hot / count,
                sharp: edges > 20 ? steps / edges * 100 : 0,
            });
        }
    }

    function visible() {
        return Array.from(
            document.querySelectorAll('canvas.of-birdy-picture')
        ).filter(function (canvas) { return canvas.offsetParent; });
    }

    function next() {
        if (document.hidden || !visible().length) {
            setTimeout(next, 500);
            return;
        }

        var frame = new Image();
        var done = false;

        function finish(ok) {
            if (done) {
                return;
            }

            done = true;

            if (ok) {
                visible().forEach(function (canvas) {
                    if (canvas.width !== W || canvas.height !== H) {
                        canvas.width = W;
                        canvas.height = H;
                    }

                    canvas.getContext('2d', { willReadFrequently: true })
                        .drawImage(frame, 0, 0, W, H);
                    measure(canvas);
                });
            }

            setTimeout(next, ok ? 120 : 1000);
        }

        frame.onload = function () { finish(true); };
        frame.onerror = function () { finish(false); };
        setTimeout(function () { finish(false); }, 10000);
        frame.src = '/of-birdy/frame.jpg?' + Date.now();
    }

    next();
})();

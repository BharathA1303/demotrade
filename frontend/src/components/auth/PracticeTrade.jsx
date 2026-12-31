import { useEffect, useRef, useState } from 'react';
import { gsap } from 'gsap';

const MOTION_OK = '(prefers-reduced-motion: no-preference)';
const START = 1000000;
const SHARES = 100;
const WINDOW = 7; // seconds of history on screen
const HEAD_X = 292; // where the plane sits in the 360-wide chart
const POINTS = 42;

// Invented, smooth price: no market data and no network calls.
const priceAt = (t) => 2480 + 21 * Math.sin(t * 0.8) + 12 * Math.sin(t * 1.7 + 1) + 5 * Math.sin(t * 3.1 + 2);
const yOf = (price) => 78 - (price - 2480) * 1.75;
const rupees = (n) => `\u20b9${Math.round(n).toLocaleString('en-IN')}`;
const signed = (n) => `${n < 0 ? '\u2212' : '+'}${rupees(Math.abs(n))}`;

/** Playable sample trade: a paper plane draws the price line, the visitor buys and sells. */
export default function PracticeTrade() {
    const rootRef = useRef(null);
    const balanceRef = useRef(null);
    const pnlRef = useRef(null);
    const time = useRef(4);
    const cash = useRef(START);
    const entry = useRef(null);
    const paint = useRef(() => {});
    const [held, setHeld] = useState(false);
    const [message, setMessage] = useState('Made-up prices, real practice. Try a trade.');

    useEffect(() => {
        const root = rootRef.current;
        const find = (name) => root.querySelector(name);
        const [line, plane] = ['.pt-t-line', '.pt-t-plane'].map(find);
        const marks = root.querySelectorAll('.pt-t-entry');
        let lastText = 0;

        const draw = (forceText) => {
            const t = time.current;
            let d = '';
            for (let i = 0; i <= POINTS; i += 1) {
                const k = i / POINTS;
                d += `${i ? 'L' : 'M'}${(k * HEAD_X).toFixed(1)} ${yOf(priceAt(t - WINDOW * (1 - k))).toFixed(1)}`;
            }
            line.setAttribute('d', d);
            const y = yOf(priceAt(t));
            const slope = (y - yOf(priceAt(t - 0.15))) / ((0.15 / WINDOW) * HEAD_X);
            plane.setAttribute('transform', `translate(${HEAD_X} ${y.toFixed(1)}) rotate(${(Math.atan(slope) * 57.3 * 0.8).toFixed(1)})`);

            if (entry.current != null) marks.forEach((m) => m.setAttribute('transform', `translate(0 ${yOf(entry.current).toFixed(1)})`));
            // Numbers change about 8 times a second so they stay readable.
            if (forceText || t - lastText > 0.12) {
                lastText = t;
                const pnl = entry.current == null ? 0 : (priceAt(t) - entry.current) * SHARES;
                balanceRef.current.textContent = rupees(cash.current + pnl);
                if (entry.current != null) {
                    pnlRef.current.textContent = signed(pnl);
                    pnlRef.current.dataset.down = pnl < 0;
                }
            }
        };
        paint.current = draw;
        draw(true);

        const mm = gsap.matchMedia(root);
        mm.add(`${MOTION_OK} and (min-width: 1024px)`, () => {
            let sinceDraw = 0;
            const tick = (_, delta) => {
                time.current += Math.min(delta, 50) / 1000;
                sinceDraw += delta;
                if (sinceDraw < 15) return; // cap at about 60 draws a second on fast screens
                sinceDraw = 0;
                draw(false);
            };
            gsap.ticker.add(tick);
            gsap.from(root, { y: 50, scale: 0.94, autoAlpha: 0, duration: 0.8, ease: 'back.out(1.4)', delay: 0.45, clearProps: 'transform,opacity,visibility' });
            return () => gsap.ticker.remove(tick);
        });
        return () => mm.revert();
    }, []);

    const trade = () => {
        const animated = window.matchMedia(MOTION_OK).matches;
        if (!animated) time.current += 1.6; // no live motion: step the price on each tap
        const price = priceAt(time.current);
        if (!held) {
            entry.current = price;
            setMessage(`${SHARES} shares at ${rupees(price)}. Sell any time.`);
        } else {
            const pnl = (price - entry.current) * SHARES;
            cash.current += pnl;
            pnlRef.current.textContent = signed(pnl);
            entry.current = null;
            setMessage(pnl >= 0 ? `You made ${rupees(pnl)}. Nicely timed.` : `You lost ${rupees(-pnl)}. Good thing it\u2019s practice.`);
        }
        setHeld(!held);
        paint.current(true);
        if (animated) {
            gsap.fromTo(rootRef.current.querySelector('.pt-t-roll'), { rotation: 0, scale: 1 },
                { keyframes: { rotation: [0, held ? 360 : -360], scale: [1, 1.35, 1] }, duration: 0.75, ease: 'power2.inOut', svgOrigin: '0 0' });
        }
    };

    return (
        <section className="pt-trade" ref={rootRef} aria-label="Try a sample trade">
            <div className="pt-t-head">
                <div>
                    <p className="pt-t-label">Virtual balance</p>
                    <p className="pt-t-balance" ref={balanceRef}>{rupees(START)}</p>
                </div>
                <p className={`pt-t-pnl${held ? ' on' : ''}`} ref={pnlRef} />
            </div>

            <svg className="pt-t-chart" viewBox="0 0 360 160" aria-hidden="true">
                <g className={`pt-t-entry${held ? ' on' : ''}`}>
                    <path d="M0 0H360" />
                </g>
                <path className="pt-t-line" />
                <g className={`pt-t-entry pt-t-tag${held ? ' on' : ''}`}>
                    <rect x="20" y="-12" width="60" height="24" rx="8" />
                    <text x="50" y="4.5" textAnchor="middle">Bought</text>
                </g>
                <g className="pt-t-plane">
                    <g className="pt-t-roll">
                        <path fill="#fff" d="M34 0L-20 -19L-8 0Z" />
                        <path fill="#BFE0FF" d="M34 0L-8 0L-14 15Z" />
                        <path fill="#8CC4FF" d="M34 0L-8 0L-11 7Z" />
                    </g>
                </g>
            </svg>

            <div className="pt-t-foot">
                <p aria-live="polite">{message}</p>
                <button type="button" onClick={trade}>{held ? 'Sell' : 'Buy'}</button>
            </div>
        </section>
    );
}

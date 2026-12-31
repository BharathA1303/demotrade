import { useEffect, useRef } from 'react';
import { gsap } from 'gsap';
import { MotionPathPlugin } from 'gsap/MotionPathPlugin';

gsap.registerPlugin(MotionPathPlugin);

const FLIGHT = 'M-80,250 C120,270 210,70 370,96 S560,190 640,96 S740,10 850,24';
const STEP = 46;

// Decorative price series: fixed shape, no real market data behind it.
const priceAt = (i) => 236 - i * 5.6 + Math.sin(i * 0.9) * 20 + Math.sin(i * 0.37) * 24;

const CANDLES = Array.from({ length: 42 }, (_, i) => {
    const open = priceAt(i);
    const close = priceAt(i + 1);
    const up = close <= open;
    const top = Math.min(open, close) - 9;
    const height = Math.abs(open - close) + 24;
    return { x: i * STEP - 14, top, bottom: top + height, up, wick: 12 + ((i * 7) % 5) * 4 };
});

/** Folded-paper candlesticks with a paper plane. Animates once, then sits nearly still. */
export default function PaperScene() {
    const svgRef = useRef(null);

    useEffect(() => {
        const svg = svgRef.current;
        const hero = svg.closest('.pt-hero');
        const mm = gsap.matchMedia(svg);

        mm.add('(prefers-reduced-motion: no-preference)', () => {
            gsap.from('.pt-candle-body', {
                scaleX: 0,
                transformOrigin: '50% 50%',
                duration: 0.7,
                ease: 'back.out(1.6)',
                stagger: 0.022,
                delay: 0.25,
            });
            gsap.fromTo('.pt-trail', { strokeDashoffset: 1 }, {
                strokeDashoffset: 0, duration: 2.6, ease: 'power2.inOut', delay: 0.5,
            });
            gsap.fromTo('.pt-plane', { opacity: 1 }, {
                motionPath: { path: FLIGHT, autoRotate: true },
                duration: 2.6,
                ease: 'power2.inOut',
                delay: 0.5,
                immediateRender: true,
            });
            gsap.to('.pt-plane-body', {
                y: -7, rotation: -4, duration: 2.2, ease: 'sine.inOut', yoyo: true, repeat: -1, delay: 3.1,
            });
        });

        // Candles lift towards the cursor. Mouse only, so touch devices do no extra work.
        mm.add('(prefers-reduced-motion: no-preference) and (hover: hover) and (min-width: 1024px)', () => {
            const lifts = gsap.utils.toArray('.pt-candle-lift').map((el) => gsap.quickTo(el, 'y', { duration: 0.5, ease: 'power3' }));
            const onMove = (e) => {
                const box = svg.getBoundingClientRect();
                const x = ((e.clientX - box.left) / box.width) * 1000;
                lifts.forEach((lift, i) => lift(-26 * Math.max(0, 1 - Math.abs(CANDLES[i].x - x) / 170)));
            };
            const onLeave = () => lifts.forEach((lift) => lift(0));
            hero.addEventListener('pointermove', onMove, { passive: true });
            hero.addEventListener('pointerleave', onLeave);
            return () => {
                hero.removeEventListener('pointermove', onMove);
                hero.removeEventListener('pointerleave', onLeave);
            };
        });

        return () => mm.revert();
    }, []);

    return (
        <svg ref={svgRef} className="pt-scene" viewBox="0 0 1000 300" preserveAspectRatio="xMidYMax meet" aria-hidden="true">
            {CANDLES.map(({ x, top, bottom, up, wick }) => (
                <g key={x} transform={`translate(${x} 0)`} className={up ? 'pt-up' : 'pt-down'}>
                    <g className="pt-candle-lift">
                        <path className="pt-wick" d={`M0 ${top - wick}V${bottom + wick}`} />
                        <g className="pt-candle-body">
                            <path className="pt-face-a" d={`M-15 ${top}L0 ${top + 6}V${bottom + 6}L-15 ${bottom}Z`} />
                            <path className="pt-face-b" d={`M15 ${top}L0 ${top + 6}V${bottom + 6}L15 ${bottom}Z`} />
                        </g>
                    </g>
                </g>
            ))}
            <path className="pt-trail" d={FLIGHT} pathLength="1" strokeDasharray="1" />
            <g className="pt-plane" transform="translate(850 24)">
                <g className="pt-plane-body">
                    <path fill="#fff" d="M34 0L-30-24L-16 0Z" />
                    <path fill="#C9DDCF" d="M34 0L-16 0L-22 18Z" />
                    <path fill="#8FB39E" d="M34 0L-16 0L-19 9Z" />
                </g>
            </g>
        </svg>
    );
}

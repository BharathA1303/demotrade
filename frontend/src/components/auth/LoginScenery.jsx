import { useEffect, useRef } from 'react';
import { gsap } from 'gsap';

const MOTION_OK = '(prefers-reduced-motion: no-preference)';
const INK = '#071F4D';

/** Coin that peeks over the form. Eyes follow the pointer and shut while a password is typed. */
export function PeekingCoin({ shy }) {
    const ref = useRef(null);

    useEffect(() => {
        const coin = ref.current; // React clears the ref before cleanup runs
        const mm = gsap.matchMedia(coin);
        mm.add(MOTION_OK, () => {
            gsap.from('.pt-coin-body', { yPercent: 75, duration: 0.9, ease: 'back.out(1.7)', delay: 0.75 });
        });
        mm.add(`${MOTION_OK} and (hover: hover)`, () => {
            const x = gsap.quickTo('.pt-pupil', 'x', { duration: 0.35, ease: 'power2' });
            const y = gsap.quickTo('.pt-pupil', 'y', { duration: 0.35, ease: 'power2' });
            const look = (e) => {
                const box = coin.getBoundingClientRect();
                const dx = e.clientX - (box.left + box.width / 2);
                const dy = e.clientY - (box.top + box.height / 2);
                const d = Math.hypot(dx, dy) || 1;
                x((dx / d) * 4.5);
                y((dy / d) * 4.5);
            };
            window.addEventListener('pointermove', look, { passive: true });
            return () => window.removeEventListener('pointermove', look);
        });
        return () => mm.revert();
    }, []);

    return (
        <div ref={ref} className={`pt-coin${shy ? ' is-shy' : ''}`} aria-hidden="true">
            <svg viewBox="0 0 140 140" className="pt-coin-body">
                <circle cx="70" cy="72" r="67" fill="#F5B400" />
                <circle cx="70" cy="67" r="65" fill="#FFD23F" />
                <circle cx="70" cy="67" r="55" fill="none" stroke="#F5B400" strokeWidth="3" strokeDasharray="1 8" strokeLinecap="round" />
                <g className="pt-eyes">
                    <circle cx="50" cy="47" r="12.5" fill="#fff" />
                    <circle cx="90" cy="47" r="12.5" fill="#fff" />
                    <g className="pt-pupil">
                        <circle cx="50" cy="47" r="6.5" fill={INK} />
                        <circle cx="90" cy="47" r="6.5" fill={INK} />
                    </g>
                </g>
                <path className="pt-lids" d="M39 46q11 9 22 0M79 46q11 9 22 0" fill="none" stroke={INK} strokeWidth="4" strokeLinecap="round" />
                <path d="M60 64q10 10 20 0" fill="none" stroke={INK} strokeWidth="4" strokeLinecap="round" />
            </svg>
        </div>
    );
}

// The wave repeats every 720 units, so sliding by one period loops without a seam.
const wave = (top, amp) => {
    let d = `M0 ${top}`;
    for (let x = 0; x < 2880; x += 720) {
        d += `Q${x + 180} ${top - amp} ${x + 360} ${top}T${x + 720} ${top}`;
    }
    return `${d}V240H0Z`;
};

const WAVES = [
    { fill: '#BCE0FF', d: wave(62, 90) },
    { fill: '#7DEBD6', d: wave(104, 76) },
    { fill: '#35B6FF', d: wave(142, 64) },
    { fill: '#0B62E6', d: wave(186, 50) },
];

/** Layered paper-cut waves from the logo. CSS transforms only, so the compositor does the work. */
export function PaperWaves() {
    return (
        <div className="pt-waves" aria-hidden="true">
            {WAVES.map(({ fill, d }) => (
                <svg key={fill} viewBox="0 0 2880 240" preserveAspectRatio="none"><path fill={fill} d={d} /></svg>
            ))}
        </div>
    );
}

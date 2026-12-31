import { useEffect, useRef } from 'react';
import { gsap } from 'gsap';
import { Draggable } from 'gsap/Draggable';
import { MotionPathPlugin } from 'gsap/MotionPathPlugin';

gsap.registerPlugin(Draggable, MotionPathPlugin);

const MOTION_OK = '(prefers-reduced-motion: no-preference)';
const DESKTOP = '(min-width: 1024px)';
const INK = '#071F4D';

/** Coin that peeks over the form. Eyes follow the pointer and shut while a password is typed. */
export function PeekingCoin({ shy }) {
    const ref = useRef(null);

    useEffect(() => {
        const mm = gsap.matchMedia(ref);
        mm.add(MOTION_OK, () => {
            gsap.from('.pt-coin-body', { yPercent: 75, duration: 0.9, ease: 'back.out(1.7)', delay: 0.75 });
        });
        mm.add(`${MOTION_OK} and (hover: hover)`, () => {
            const x = gsap.quickTo('.pt-pupil', 'x', { duration: 0.35, ease: 'power2' });
            const y = gsap.quickTo('.pt-pupil', 'y', { duration: 0.35, ease: 'power2' });
            const look = (e) => {
                const box = ref.current.getBoundingClientRect();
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

function Note({ tilt, paper, ink }) {
    return (
        <g transform={`rotate(${tilt})`}>
            <g className="pt-note" data-tilt={tilt}>
                <rect x="-160" y="-76" width="320" height="152" rx="20" fill="#fff" />
                <rect x="-151" y="-67" width="302" height="134" rx="13" fill={paper} />
                <rect x="-141" y="-57" width="282" height="114" rx="8" fill="none" stroke={ink} strokeWidth="2" strokeDasharray="7 5" />
                <circle cx="-91" cy="0" r="35" fill="#fff" />
                <circle cx="-102" cy="-7" r="4.5" fill={INK} />
                <circle cx="-80" cy="-7" r="4.5" fill={INK} />
                <path d="M-106 9q15 14 30 0" fill="none" stroke={INK} strokeWidth="4" strokeLinecap="round" />
                <text x="42" y="8" textAnchor="middle" className="pt-note-amount">{'\u20b9'}10,00,000</text>
                <text x="42" y="32" textAnchor="middle" className="pt-note-small">Bank of Pretend</text>
            </g>
        </g>
    );
}

/** Sticker toys beside the headline. On desktop they can be picked up and spring back. */
export function StickerToys() {
    const ref = useRef(null);

    useEffect(() => {
        const mm = gsap.matchMedia(ref);
        mm.add(`${MOTION_OK} and ${DESKTOP}`, () => {
            // Notes start as one stack, then fan out.
            gsap.from('.pt-note', {
                rotation: (_, el) => -el.dataset.tilt, svgOrigin: '0 0', duration: 1.2, ease: 'elastic.out(1, .6)', delay: 0.7,
            });
            gsap.from('.pt-toy-notes svg', { scale: 0.4, autoAlpha: 0, duration: 0.6, ease: 'back.out(1.6)', delay: 0.4 });
            gsap.from('.pt-pop', { scale: 0, rotation: -40, duration: 0.8, ease: 'back.out(2)', stagger: 0.14, delay: 0.95 });
            gsap.from('.pt-plane', {
                motionPath: { path: [{ x: -760, y: 210 }, { x: -420, y: -40 }, { x: -170, y: 130 }, { x: 0, y: 0 }], curviness: 1.4 },
                rotation: 35, duration: 2.2, ease: 'power2.inOut', delay: 0.4,
            });
            gsap.to('.pt-plane svg', { y: -9, rotation: 5, duration: 2.1, ease: 'sine.inOut', yoyo: true, repeat: -1, delay: 2.6 });

            const toys = Draggable.create(ref.current.querySelectorAll('.pt-toy'), {
                type: 'x,y',
                onPress() { gsap.to(this.target.firstElementChild, { scale: 1.07, duration: 0.2, overwrite: 'auto' }); },
                onRelease() {
                    gsap.to(this.target.firstElementChild, { scale: 1, duration: 0.3, overwrite: 'auto' });
                    gsap.to(this.target, { x: 0, y: 0, duration: 1.1, ease: 'elastic.out(1, .5)' });
                },
            });
            return () => toys.forEach((t) => t.kill());
        });
        return () => mm.revert();
    }, []);

    return (
        <div className="pt-toys" ref={ref} aria-hidden="true">
            <div className="pt-toy pt-toy-notes">
                <svg viewBox="-205 -150 410 300">
                    <Note tilt={-24} paper="#8CCBFF" ink="#0B62E6" />
                    <Note tilt={10} paper="#FFD23F" ink="#C98A00" />
                    <Note tilt={-7} paper="#7DEBD6" ink="#0C8F86" />
                </svg>
            </div>
            <div className="pt-toy pt-toy-arrow">
                <svg viewBox="0 0 120 120" className="pt-pop">
                    <circle cx="60" cy="60" r="58" fill="#fff" />
                    <circle cx="60" cy="60" r="50" fill="#0B62E6" />
                    <path d="M38 82L80 40M50 38h32v32" fill="none" stroke="#fff" strokeWidth="12" strokeLinecap="round" strokeLinejoin="round" />
                </svg>
            </div>
            <div className="pt-toy pt-toy-bubble">
                <div className="pt-pop">Lost {'\u20b9'}4,000? <b>No you didn{'\u2019'}t.</b></div>
            </div>
            <div className="pt-toy pt-plane">
                <svg viewBox="0 0 130 90">
                    <g stroke={INK} strokeWidth="3" strokeLinejoin="round">
                        <path fill="#fff" d="M126 8L4 38L42 52Z" />
                        <path fill="#9FD0FF" d="M126 8L42 52L46 84L64 60Z" />
                        <path fill="#fff" d="M126 8L58 57L92 76Z" />
                    </g>
                </svg>
            </div>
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

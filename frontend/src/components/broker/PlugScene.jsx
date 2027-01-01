import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { gsap } from 'gsap';

const MOTION_OK = '(prefers-reduced-motion: no-preference)';
const INK = '#071F4D';
const OUT = -84; // how far the plug rests from the socket, in viewBox units
// Desktop: the cable climbs out of the waves. Phone: it comes in from the edge of the screen.
const CABLE = 'M130 960C60 800 240 700 262 590C282 490 180 450 150 520C122 590 206 640 262 560C330 450 20 420 24 320C26 268 48 240 84 240';
const CABLE_PHONE = 'M-760 330C-560 330 -520 170 -360 200C-220 226 -160 240 84 240';

const Z = ({ x, y, s }) => (
    <path className="bs-z" d={`M${x} ${y}h${s}l${-s} ${s}h${s}`} />
);

/**
 * A sleeping coin with a charging port. Choosing a broker plugs that broker's cable in and
 * wakes it up; while connecting, data runs along the cable.
 */
export default function PlugScene({ broker, busy }) {
    const ref = useRef(null);
    const [plugged, setPlugged] = useState(null); // broker whose logo is on the plug
    const [awake, setAwake] = useState(false);
    const pluggedId = useRef(null);

    useLayoutEffect(() => {
        const scene = ref.current; // React clears the ref before cleanup runs
        const ctx = gsap.context(() => {
            gsap.set('.bs-lead', { x: OUT });
            if (window.matchMedia(MOTION_OK).matches) {
                gsap.from('.bs-hop', { y: 120, scale: 0.6, transformOrigin: '50% 100%', duration: 0.9, ease: 'back.out(1.5)', delay: 0.15 });
                gsap.from('.bs-arrive', { x: -420, duration: 1, ease: 'power3.out', delay: 0.35 });
            }
        }, scene);
        return () => ctx.revert();
    }, []);

    useEffect(() => {
        if (!broker) return undefined;
        const scene = ref.current;
        const lead = scene.querySelector('.bs-lead');
        const coin = scene.querySelector('.bs-squash');
        const swap = () => {
            pluggedId.current = broker.id;
            setPlugged(broker);
        };
        if (!window.matchMedia(MOTION_OK).matches) {
            gsap.set(lead, { x: 0 });
            swap();
            setAwake(true);
            return undefined;
        }
        const tl = gsap.timeline();
        if (pluggedId.current && pluggedId.current !== broker.id) {
            tl.call(setAwake, [false]).to(lead, { x: OUT - 30, duration: 0.28, ease: 'power2.in' });
        }
        tl.call(swap)
            .to(lead, { x: OUT - 22, duration: 0.16, ease: 'power2.out' })
            .to(lead, { x: 0, duration: 0.26, ease: 'power3.in' })
            .call(setAwake, [true])
            .to(coin, { scaleX: 0.93, scaleY: 1.06, x: 8, transformOrigin: '50% 100%', duration: 0.1, ease: 'power2.out' })
            .to(coin, { scaleX: 1, scaleY: 1, x: 0, duration: 0.7, ease: 'elastic.out(1.1, .45)' });
        return () => tl.kill();
    }, [broker]);

    return (
        <div className="bs-scene" aria-hidden="true">
            <svg ref={ref} viewBox="0 0 560 560" className={`${awake ? 'is-awake' : ''}${busy ? ' is-busy' : ''}`}>
                <circle className="bs-halo bs-halo-far" cx="390" cy="240" r="226" />
                <circle className="bs-halo bs-halo-near" cx="390" cy="240" r="184" />

                <g className="bs-arrive">
                    <g className="bs-lead">
                        {[['desk', CABLE], ['phone', CABLE_PHONE]].map(([kind, d]) => (
                            <g key={kind} className={`bs-cable bs-cable-${kind}`}>
                                <path d={d} stroke="#063F9B" strokeWidth="20" />
                                <path d={d} stroke="#0B62E6" strokeWidth="13" />
                                <path className="bs-flow" d={d} stroke="#7DEBD6" strokeWidth="7" />
                            </g>
                        ))}
                        <path d="M192 222h58M192 258h58" stroke="#F5B400" strokeWidth="13" strokeLinecap="round" />
                        <rect x="184" y="200" width="24" height="80" rx="8" fill={INK} />
                        <rect x="74" y="188" width="118" height="112" rx="26" fill="#063F9B" />
                        <rect x="74" y="180" width="118" height="112" rx="26" fill="#fff" />
                        {plugged?.logoSrc ? (
                            <image href={plugged.logoSrc} x="84" y="187" width="98" height="98" clipPath="inset(0 round 18px)" />
                        ) : plugged ? (
                            <text x="133" y="242" textAnchor="middle" fontSize="20" fontWeight="800" fill={plugged.color}>{plugged.logoText}</text>
                        ) : (
                            <path d="M140 206l-28 36h20l-6 26 28-36h-20z" fill="#BCE0FF" />
                        )}
                    </g>
                </g>

                <g className="bs-hop">
                    <g className="bs-squash">
                        <g className="bs-breathe">
                            <circle cx="390" cy="252" r="142" fill="#F5B400" />
                            <circle cx="390" cy="240" r="140" fill="#FFD23F" />
                            <circle cx="390" cy="240" r="120" fill="none" stroke="#F5B400" strokeWidth="6" strokeDasharray="1 16" strokeLinecap="round" />
                            <g className="bs-open">
                                <circle cx="358" cy="208" r="27" fill="#fff" />
                                <circle cx="442" cy="208" r="27" fill="#fff" />
                                <circle cx="354" cy="210" r="14" fill={INK} />
                                <circle cx="438" cy="210" r="14" fill={INK} />
                                <circle cx="359" cy="204" r="5" fill="#fff" />
                                <circle cx="443" cy="204" r="5" fill="#fff" />
                            </g>
                            <path className="bs-shut" d="M334 210q24 18 48 0M418 210q24 18 48 0" />
                            <path className="bs-open" d="M368 258h64a32 32 0 0 1-64 0z" fill={INK} />
                            <path className="bs-shut" d="M388 268q12 8 24 0" />
                            <rect x="230" y="194" width="42" height="92" rx="15" fill={INK} />
                            <rect className="bs-led" x="246" y="210" width="10" height="60" rx="5" />
                        </g>
                    </g>
                </g>

                <g className="bs-zzz"><Z x={494} y={96} s={22} /><Z x={528} y={42} s={32} /></g>
            </svg>
        </div>
    );
}

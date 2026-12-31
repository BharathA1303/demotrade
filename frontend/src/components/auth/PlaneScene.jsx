import { useEffect, useRef } from 'react';
import { gsap } from 'gsap';

const MOTION_OK = '(prefers-reduced-motion: no-preference)';
// Rises out of the waves, makes one loop, and ends under the plane.
const FLIGHT = 'M-230 720C10 640 236 540 262 392C280 300 176 268 150 340C124 416 226 452 306 392C352 356 372 306 408 262';
const END = { x: 408, y: 262, angle: -50.7 };

function Cloud({ x, y, s, className }) {
    return (
        <g transform={`translate(${x} ${y}) scale(${s})`}>
            <g className={className}>
                <path fill="#C6E2FF" d="M22 70a30 30 0 0 1 4-59 46 46 0 0 1 84-6 34 34 0 0 1 46 26 20 20 0 0 1-2 39z" transform="translate(7 9)" />
                <path fill="#fff" d="M22 70a30 30 0 0 1 4-59 46 46 0 0 1 84-6 34 34 0 0 1 46 26 20 20 0 0 1-2 39z" />
            </g>
        </g>
    );
}

/** The hero picture: a folded-paper plane pulling the logo's ribbon through paper clouds. */
export default function PlaneScene() {
    const ref = useRef(null);
    const flight = useRef(null);

    useEffect(() => {
        // Hold the element itself: React clears ref.current before this effect is cleaned up,
        // and GSAP still calls back into the animation while reverting it.
        const scene = ref.current;
        const mm = gsap.matchMedia(scene);

        mm.add(`${MOTION_OK} and (min-width: 1024px)`, () => {
            // Place the plane from the ribbon's own path, so the two can never come apart.
            const ribbon = scene.querySelector('.pt-ribbon');
            const plane = scene.querySelector('.pt-plane');
            const rest = plane.getAttribute('transform');
            const length = ribbon.getTotalLength();
            const pose = { progress: 0 };
            const place = () => {
                const at = pose.progress * length;
                const p = ribbon.getPointAtLength(at);
                const a = ribbon.getPointAtLength(Math.max(0, at - 2));
                const b = ribbon.getPointAtLength(Math.min(length, at + 2));
                const angle = (Math.atan2(b.y - a.y, b.x - a.x) * 180) / Math.PI;
                plane.setAttribute('transform', `translate(${p.x.toFixed(2)} ${p.y.toFixed(2)}) rotate(${angle.toFixed(2)}) scale(${(0.45 + 0.55 * pose.progress).toFixed(3)})`);
                scene.style.setProperty('--trail', 1 - pose.progress);
            };
            place();
            flight.current = gsap.fromTo(pose, { progress: 0 }, { progress: 1, duration: 2.4, ease: 'power2.inOut', delay: 0.35, onUpdate: place });
            gsap.from('.pt-cloud', { scale: 0, transformOrigin: '50% 80%', duration: 0.8, ease: 'back.out(1.6)', stagger: 0.12, delay: 0.3 });
            return () => {
                flight.current = null;
                plane.setAttribute('transform', rest);
                scene.style.removeProperty('--trail');
            };
        });

        // Gentle depth: the plane and clouds shift by different amounts as the mouse moves.
        mm.add(`${MOTION_OK} and (hover: hover) and (min-width: 1024px)`, () => {
            const layers = [['.pt-near', 16], ['.pt-far', -9]].map(([layer, reach]) => ({
                reach,
                x: gsap.quickTo(layer, 'x', { duration: 0.9, ease: 'power3' }),
                y: gsap.quickTo(layer, 'y', { duration: 0.9, ease: 'power3' }),
            }));
            const move = (e) => layers.forEach(({ reach, x, y }) => {
                x((e.clientX / window.innerWidth - 0.5) * reach);
                y((e.clientY / window.innerHeight - 0.5) * reach);
            });
            window.addEventListener('pointermove', move, { passive: true });
            return () => window.removeEventListener('pointermove', move);
        });

        return () => mm.revert();
    }, []);

    const flyAgain = () => {
        if (flight.current && !flight.current.isActive()) flight.current.restart(false);
    };

    return (
        <svg className="pt-scene" ref={ref} viewBox="0 0 540 560" aria-hidden="true">
            <g className="pt-far">
                <Cloud className="pt-cloud" x={150} y={36} s={0.72} />
                <Cloud className="pt-cloud" x={350} y={330} s={1.05} />
            </g>
            <g className="pt-near">
                <path className="pt-ribbon pt-ribbon-under" d={FLIGHT} pathLength="1" />
                <path className="pt-ribbon" d={FLIGHT} pathLength="1" />
                <g className="pt-plane" transform={`translate(${END.x} ${END.y}) rotate(${END.angle})`} onClick={flyAgain}>
                    <g className="pt-sway">
                        <path fill="#35B6FF" d="M172 0L-96 -98L-40 -6Z" />
                        <path fill="#063F9B" d="M172 0L-40 -6L-58 44L-14 22Z" />
                        <path fill="#0B62E6" d="M172 0L-14 22L-66 92Z" />
                    </g>
                </g>
            </g>
        </svg>
    );
}

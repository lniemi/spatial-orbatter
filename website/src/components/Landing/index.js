import React, {useEffect, useRef, useState} from 'react';
import clsx from 'clsx';
import Link from '@docusaurus/Link';
import useBaseUrl from '@docusaurus/useBaseUrl';
import {useActiveDocContext} from '@docusaurus/plugin-content-docs/client';
import Shot from '@site/src/components/Shot';
import styles from './styles.module.css';

/** The address of a page in the version being read, so the released docs and the ones on
 * develop each link to their own pages. */
function useDocPath(id) {
  const fallback = useBaseUrl(`/${id}`);
  const {activeVersion} = useActiveDocContext(undefined);
  return activeVersion?.docs.find((doc) => doc.id === id)?.path ?? fallback;
}

function Action({doc, label, primary}) {
  return (
    <Link className={clsx(styles.action, primary && styles.primary)} to={useDocPath(doc)}>
      {label}
    </Link>
  );
}

/** The recorded map, framed as a map sheet. It plays by itself unless the reader has asked
 * for reduced motion; then it waits, with controls. */
function Loop({loop}) {
  const video = useRef(null);
  const [still, setStill] = useState(false);
  const webm = useBaseUrl(loop.webm);
  const mp4 = useBaseUrl(loop.mp4);
  const poster = useBaseUrl(loop.poster);
  useEffect(() => {
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      setStill(true);
      return;
    }
    video.current?.play().catch(() => setStill(true));
  }, []);
  return (
    <figure className={styles.sheet}>
      <div className={styles.frame}>
        {(loop.ticks?.x ?? []).map((tick) => (
          <span key={`x${tick.at}`} className={styles.tickX} style={{left: `${tick.at}%`}}>
            {tick.label}
          </span>
        ))}
        {(loop.ticks?.y ?? []).map((tick) => (
          <span key={`y${tick.at}`} className={styles.tickY} style={{top: `${tick.at}%`}}>
            {tick.label}
          </span>
        ))}
        <video
          ref={video}
          muted
          loop
          playsInline
          controls={still}
          preload="metadata"
          poster={poster}
          width={loop.width}
          height={loop.height}
          aria-label={loop.alt}>
          <source src={webm} type="video/webm" />
          <source src={mp4} type="video/mp4" />
        </video>
      </div>
      <figcaption className={styles.margin}>
        <span>{loop.caption}</span>
        <span>{loop.datum}</span>
      </figcaption>
    </figure>
  );
}

export function Hero({title, actions = [], facts = [], loop, children}) {
  return (
    <div className={styles.hero}>
      <div className={styles.head}>
        <h1 className={styles.title}>{title}</h1>
        <div className={styles.lead}>
          {children}
          <div className={styles.actions}>
            {actions.map((action, index) => (
              <Action key={action.doc} {...action} primary={index === 0} />
            ))}
          </div>
        </div>
      </div>
      {loop && <Loop loop={loop} />}
      {facts.length > 0 && (
        <ul className={styles.facts}>
          {facts.map((fact) => (
            <li key={fact}>{fact}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** A film on Vimeo in the sheet's frame. `dnt` asks the player not to track the reader, and
 * the frame loads only when it nears the screen. */
export function Film({id, title, caption, datum}) {
  return (
    <figure className={clsx(styles.sheet, styles.film)}>
      <div className={clsx(styles.frame, styles.player)}>
        <iframe
          src={`https://player.vimeo.com/video/${id}?dnt=1&autopause=0`}
          title={title}
          loading="lazy"
          allow="fullscreen; picture-in-picture; encrypted-media"
          referrerPolicy="strict-origin-when-cross-origin"
          allowFullScreen
        />
      </div>
      <figcaption className={styles.margin}>
        <span>{caption}</span>
        <span>{datum}</span>
      </figcaption>
    </figure>
  );
}

export function Tour({children}) {
  return <div className={styles.tour}>{children}</div>;
}

/** Text beside screenshots of the thing it describes. `shots` is a list of
 * `{src, alt, narrow}`; the sides alternate down the page by themselves. */
export function TourRow({title, shots = [], children}) {
  const crops = shots.length > 1 || shots.some((shot) => shot.narrow);
  return (
    <section className={styles.row}>
      <div className={styles.text}>
        <h2>{title}</h2>
        {children}
      </div>
      <div className={clsx(styles.shots, crops && styles.crops)}>
        {shots.map((shot) => (
          <Shot key={shot.src} {...shot} />
        ))}
      </div>
    </section>
  );
}

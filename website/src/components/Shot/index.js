import React, {useRef} from 'react';
import clsx from 'clsx';
import useBaseUrl from '@docusaurus/useBaseUrl';
import styles from './styles.module.css';

/** A screenshot in a frame with its caption below; a click opens it full size. `narrow`
 * keeps a panel or dialog crop at its own width instead of stretching it to the column. */
export default function Shot({src, alt, narrow = false}) {
  const url = useBaseUrl(src);
  const dialog = useRef(null);
  return (
    <figure className={clsx(styles.shot, narrow && styles.narrow)}>
      <button
        type="button"
        className={styles.open}
        onClick={() => dialog.current?.showModal()}
        aria-label={`${alt}: open full size`}>
        <img src={url} alt={alt} loading="lazy" decoding="async" />
      </button>
      <figcaption>{alt}</figcaption>
      {/* A click anywhere closes it, as Escape does by itself. */}
      <dialog ref={dialog} className={styles.lightbox} onClick={() => dialog.current?.close()}>
        <img src={url} alt={alt} loading="lazy" />
      </dialog>
    </figure>
  );
}

/** Two or three narrow shots side by side, wrapping on a small screen. */
export function Shots({children}) {
  return <div className={styles.row}>{children}</div>;
}

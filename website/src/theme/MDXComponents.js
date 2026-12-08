import MDXComponents from '@theme-original/MDXComponents';
import Shot, {Shots} from '@site/src/components/Shot';
import {Film, Hero, Tour, TourRow} from '@site/src/components/Landing';

// Registered for every page, so the Markdown files use them without an import line.
export default {...MDXComponents, Shot, Shots, Film, Hero, Tour, TourRow};

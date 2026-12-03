const backendUrl = process.env.RENDER_BACKEND_URL;
const backend = backendUrl && URL.canParse(backendUrl) ? new URL(backendUrl) : null;

if (!backend || backend.protocol !== 'https:' || backend.username || backend.password ||
    backend.pathname !== '/' || backend.search || backend.hash) {
  throw new Error('Set RENDER_BACKEND_URL to the HTTPS origin of the Render service.');
}

export const config = {
  framework: 'vite',
  buildCommand: 'npm run build',
  outputDirectory: 'dist',
  rewrites: [
    { source: '/health', destination: `${backend.origin}/health` },
    { source: '/api/:path*', destination: `${backend.origin}/api/:path*` },
  ],
};

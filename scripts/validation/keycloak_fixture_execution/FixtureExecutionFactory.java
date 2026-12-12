package org.veritas.rehearsal;

import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.security.GeneralSecurityException;
import java.security.KeyFactory;
import java.security.MessageDigest;
import java.security.Signature;
import java.security.cert.CRLException;
import java.security.cert.CertificateFactory;
import java.security.cert.X509CRL;
import java.security.cert.X509Certificate;
import java.security.spec.X509EncodedKeySpec;
import java.time.Instant;
import java.util.Base64;
import java.util.Date;
import java.util.HexFormat;
import java.util.UUID;

import jakarta.ws.rs.Consumes;
import jakarta.ws.rs.HeaderParam;
import jakarta.ws.rs.POST;
import jakarta.ws.rs.Path;
import jakarta.ws.rs.PathParam;
import jakarta.ws.rs.core.HttpHeaders;
import jakarta.ws.rs.core.MediaType;
import jakarta.ws.rs.core.Response;
import jakarta.ws.rs.ext.Provider;

import org.keycloak.connections.jpa.JpaConnectionProvider;
import org.keycloak.models.KeycloakSession;
import org.keycloak.models.KeycloakSessionFactory;
import org.keycloak.services.managers.AppAuthManager;
import org.keycloak.services.resource.RealmResourceProvider;
import org.keycloak.services.resource.RealmResourceProviderFactory;
import org.keycloak.services.util.MtlsHoKTokenUtil;
import org.keycloak.services.x509.X509ClientCertificateLookup;
import org.keycloak.Config;

/** Disposable, opt-in endpoint for the signed role-grant rehearsal. */
public final class FixtureExecutionFactory implements RealmResourceProviderFactory {
    @Override
    public String getId() {
        return "veritas-fixture-execution";
    }

    @Override
    public RealmResourceProvider create(KeycloakSession session) {
        return new RealmResourceProvider() {
            @Override
            public Object getResource() {
                return new FixtureExecutionResource(session);
            }

            @Override
            public void close() {}
        };
    }

    @Override
    public void init(Config.Scope config) {}

    @Override
    public void postInit(KeycloakSessionFactory factory) {}

    @Override
    public void close() {}

    @Provider
    public static final class FixtureExecutionResource {
        private static final int MAX_AUTHORIZATION_BYTES = 262_144;
        private static final String CALLER_CLIENT = "etr07-executor";
        private static final String EXECUTION_AUDIENCE = "etr07-execution";
        private final KeycloakSession session;

        public FixtureExecutionResource(KeycloakSession session) {
            this.session = session;
        }

        private static Response rejection(Response.Status status) {
            return Response.status(status)
                .type(MediaType.TEXT_PLAIN_TYPE)
                .entity(status.getReasonPhrase())
                .build();
        }

        private boolean clientCertificateRevoked() throws GeneralSecurityException, IOException {
            var request = session.getContext().getHttpRequest();
            var lookup = session.getProvider(X509ClientCertificateLookup.class);
            var chain = lookup == null ? null : lookup.getCertificateChain(request);
            if (chain == null || chain.length == 0) {
                throw new CRLException("Client certificate unavailable");
            }

            var certificates = CertificateFactory.getInstance("X.509");
            X509Certificate issuer;
            try (var input = Files.newInputStream(java.nio.file.Path.of("/opt/keycloak/conf/etr07-trust/client-ca.pem"))) {
                issuer = (X509Certificate) certificates.generateCertificate(input);
            }
            X509CRL crl;
            try (var input = Files.newInputStream(java.nio.file.Path.of("/opt/keycloak/conf/etr07-revocation/active.pem"))) {
                crl = (X509CRL) certificates.generateCRL(input);
            }

            var now = new Date();
            var clientCertificate = chain[0];
            if (!issuer.getSubjectX500Principal().equals(clientCertificate.getIssuerX500Principal())
                || !issuer.getSubjectX500Principal().equals(crl.getIssuerX500Principal())
                || crl.hasUnsupportedCriticalExtension() || crl.getThisUpdate().after(now)
                || crl.getNextUpdate() == null || !now.before(crl.getNextUpdate())) {
                throw new CRLException("Invalid or stale client certificate revocation list");
            }
            issuer.checkValidity(now);
            clientCertificate.verify(issuer.getPublicKey());
            crl.verify(issuer.getPublicKey());
            var approved = java.nio.file.Path.of("/opt/keycloak/conf/etr07-crl-approval/approved.txt");
            String pin = crlPin(crl);
            if (!pin.equals(Files.readString(approved, StandardCharsets.US_ASCII).strip())) {
                throw new CRLException("Client certificate revocation list does not match the local approval");
            }
            verifyIndependentApproval(pin, issuer,
                java.nio.file.Path.of("/opt/keycloak/conf/etr07-authority-verifier/verify.der"));
            return crl.getRevokedCertificate(clientCertificate.getSerialNumber()) != null;
        }

        private static String crlPin(X509CRL crl) throws GeneralSecurityException {
            // This fixture issues CRL numbers 1 through 127. Require a canonical DER INTEGER in the extension.
            byte[] number = crl.getExtensionValue("2.5.29.20");
            if (number == null || number.length != 5 || number[0] != 0x04 || number[1] != 3
                || number[2] != 0x02 || number[3] != 1 || number[4] <= 0) {
                throw new CRLException("Unsupported fixture CRL number");
            }
            byte[] digest = MessageDigest.getInstance("SHA-256").digest(crl.getEncoded());
            return number[4] + " " + HexFormat.of().formatHex(digest);
        }

        private static void verifyIndependentApproval(String pin, X509Certificate issuer, java.nio.file.Path publicKeyPath)
            throws GeneralSecurityException, IOException {
            String nonce = UUID.randomUUID().toString();
            var url = URI.create("http://127.0.0.1:18444/approval/" + nonce).toURL();
            var connection = (HttpURLConnection) url.openConnection(java.net.Proxy.NO_PROXY);
            connection.setConnectTimeout(1500);
            connection.setReadTimeout(1500);
            connection.setInstanceFollowRedirects(false);
            String response;
            try {
                if (connection.getResponseCode() != HttpURLConnection.HTTP_OK) {
                    throw new IOException("Independent CRL approval unavailable");
                }
                try (var input = connection.getInputStream()) {
                    response = new String(input.readNBytes(1025), StandardCharsets.US_ASCII);
                }
            } finally {
                connection.disconnect();
            }
            byte[] scopeDigest = MessageDigest.getInstance("SHA-256").digest(issuer.getEncoded());
            String prefix = "veritas.fixture-crl-approval/v1 " + nonce + " "
                + HexFormat.of().formatHex(scopeDigest) + " " + pin + " ";
            String[] parts = response.split("\n", -1);
            if (response.length() > 1024 || parts.length != 2 || !parts[0].startsWith(prefix)
                || !parts[0].substring(prefix.length()).matches("[0-9]{1,12}")
                || Long.parseLong(parts[0].substring(prefix.length())) <= Instant.now().getEpochSecond()) {
                throw new CRLException("Independent CRL approval mismatch or expiry");
            }
            var key = KeyFactory.getInstance("Ed25519").generatePublic(
                new X509EncodedKeySpec(Files.readAllBytes(publicKeyPath)));
            var signature = Signature.getInstance("Ed25519");
            signature.initVerify(key);
            signature.update(parts[0].getBytes(StandardCharsets.US_ASCII));
            try {
                if (!signature.verify(Base64.getDecoder().decode(parts[1]))) {
                    throw new CRLException("Invalid independent CRL approval signature");
                }
            } catch (IllegalArgumentException e) {
                throw new CRLException("Malformed independent CRL approval signature", e);
            }
        }

        @POST
        @Path("users/{userId}/roles/{roleId}")
        @Consumes(MediaType.APPLICATION_JSON)
        public Response grant(
            @HeaderParam(HttpHeaders.AUTHORIZATION) String authorizationHeader,
            @PathParam("userId") UUID userId,
            @PathParam("roleId") UUID roleId,
            InputStream body
        ) throws IOException {
            var realm = session.getContext().getRealm();
            if (!"1".equals(System.getenv("ETR07_FIXTURE_EXECUTION_ENABLED"))
                || realm == null || !realm.getName().startsWith("etr07-")) {
                return rejection(Response.Status.NOT_FOUND);
            }
            if (authorizationHeader == null || !authorizationHeader.startsWith("Bearer ")
                || authorizationHeader.length() <= 7 || authorizationHeader.length() > 16_384) {
                return rejection(Response.Status.FORBIDDEN);
            }
            var caller = new AppAuthManager.BearerTokenAuthenticator(session)
                .setAudience(EXECUTION_AUDIENCE)
                .setTokenString(authorizationHeader.substring(7))
                .authenticate();
            if (caller == null || caller.client() == null || !CALLER_CLIENT.equals(caller.client().getClientId())
                || !caller.client().isServiceAccountsEnabled()
                || !caller.client().getId().equals(caller.user().getServiceAccountClientLink())) {
                return rejection(Response.Status.FORBIDDEN);
            }

            var confirmation = caller.token().getConfirmation();
            if (confirmation == null || confirmation.getCertThumbprint() == null
                || !MtlsHoKTokenUtil.verifyTokenBindingWithClientCertificate(
                    caller.token(), session.getContext().getHttpRequest(), session)) {
                return Response.status(Response.Status.UNAUTHORIZED)
                    .header(HttpHeaders.WWW_AUTHENTICATE, "Bearer error=\"invalid_token\"")
                    .build();
            }

            try {
                if (clientCertificateRevoked()) {
                    return rejection(Response.Status.FORBIDDEN);
                }
            } catch (GeneralSecurityException | IOException e) {
                return rejection(Response.Status.SERVICE_UNAVAILABLE);
            }

            if (body == null) {
                return rejection(Response.Status.BAD_REQUEST);
            }
            byte[] artifact = body.readNBytes(MAX_AUTHORIZATION_BYTES + 1);
            if (artifact.length == 0 || artifact.length > MAX_AUTHORIZATION_BYTES) {
                return rejection(Response.Status.BAD_REQUEST);
            }

            var user = session.users().getUserById(realm, userId.toString());
            var role = session.roles().getRoleById(realm, roleId.toString());
            var client = realm.getClientByClientId("etr07-client");
            if (user == null || role == null || client == null || !role.isClientRole()
                || !role.getName().equals("etr07-role") || !role.getContainerId().equals(client.getId())) {
                return rejection(Response.Status.NOT_FOUND);
            }
            if (user.hasDirectRole(role)) {
                return rejection(Response.Status.CONFLICT);
            }

            var database = session.getProvider(JpaConnectionProvider.class).getEntityManager();
            database.createNativeQuery("SELECT set_config('veritas.fixture_native_authorization', ?1, true)")
                .setParameter(1, new String(artifact, StandardCharsets.UTF_8))
                .getSingleResult();
            user.grantRole(role);
            database.flush();
            return Response.noContent().build();
        }
    }
}
